/* Private PG18.7 receipt collector. Built only for the tested backend ABI. */
#include "postgres.h"
#include "fmgr.h"
#include "funcapi.h"
#include "access/genam.h"
#include "access/heapam.h"
#include "access/table.h"
#include "access/tableam.h"
#include "access/xact.h"
#include "access/xlog.h"
#include "catalog/pg_am_d.h"
#include "catalog/pg_inherits.h"
#include "catalog/pg_opclass_d.h"
#include "catalog/pg_type_d.h"
#include "miscadmin.h"
#include "storage/bufmgr.h"
#include "utils/array.h"
#include "utils/builtins.h"
#include "utils/fmgroids.h"
#include "utils/fmgrprotos.h"
#include "utils/lsyscache.h"
#include "utils/rel.h"
#include "utils/snapmgr.h"
#include "varatt.h"

#if PG_VERSION_NUM != 180007
#error "PostgreSQL 18.7 is required."
#endif
#ifndef ALLOW_LINUX_BUILD
#if !defined(__APPLE__) || !defined(__aarch64__)
#error "This experimental collector is restricted to the tested PostgreSQL 18.7 macOS arm64 build."
#endif
#endif

PG_MODULE_MAGIC;
PG_FUNCTION_INFO_V1(receipt_capture);
PG_FUNCTION_INFO_V1(receipt_capture_gated);

#define MAX_PAYLOAD 512
typedef struct
{
    ItemPointerData tid;
    TransactionId xmin;
    TransactionId xmax;
    int len;
    char bytes[MAX_PAYLOAD];
} Capture;

static bool
attribute_ok(TupleDesc desc, int n, Oid type, const char *name)
{
    Form_pg_attribute a = TupleDescAttr(desc, n);
    return a->atttypid == type && a->attnotnull && !a->attisdropped &&
        !a->attgenerated && strcmp(NameStr(a->attname), name) == 0;
}

/* Caller holds the selected slot pin AND its shared content lock throughout. */
static const char *
copy_locked(Relation rel, BufferHeapTupleTableSlot *slot, Snapshot snap,
            int *captured_key, Capture *out)
{
    Buffer buf = slot->buffer;
    HeapTuple tup = slot->base.tuple;
    Page page = BufferGetPage(buf);
    RelFileLocator locator;
    ForkNumber fork;
    BlockNumber block;
    OffsetNumber off;
    ItemId line;
    bool isnull;
    Datum id;
    struct varlena *v;

    BufferGetTag(buf, &locator, &fork, &block);
    if (!tup || !RelFileLocatorEquals(locator, rel->rd_locator) ||
        fork != MAIN_FORKNUM || tup->t_tableOid != RelationGetRelid(rel) ||
        !ItemPointerEquals(&tup->t_self, &slot->base.base.tts_tid) ||
        ItemPointerGetBlockNumber(&tup->t_self) != block)
        return "identity";
    off = ItemPointerGetOffsetNumber(&tup->t_self);
    if (off < FirstOffsetNumber || off > PageGetMaxOffsetNumber(page))
        return "identity";
    line = PageGetItemId(page, off);
    if (!ItemIdIsNormal(line) || PageGetItem(page, line) != (Item) tup->t_data ||
        ItemIdGetLength(line) != tup->t_len)
        return "identity";
    if (!HeapTupleSatisfiesVisibility(tup, snap, buf))
        return "visibility";
    id = heap_getattr(tup, 1, RelationGetDescr(rel), &isnull);
    if (isnull)
        return "key";
    *captured_key = DatumGetInt32(id);
    v = (struct varlena *) DatumGetPointer(heap_getattr(tup, 2, RelationGetDescr(rel), &isnull));
    if (isnull || VARATT_IS_EXTERNAL(v) || VARATT_IS_COMPRESSED(v) ||
        VARSIZE_ANY_EXHDR(v) > MAX_PAYLOAD)
        return "payload";
    out->tid = tup->t_self;
    out->xmin = HeapTupleHeaderGetRawXmin(tup->t_data);
    out->xmax = HeapTupleHeaderGetRawXmax(tup->t_data);
    out->len = VARSIZE_ANY_EXHDR(v);
    memcpy(out->bytes, VARDATA_ANY(v), out->len);
    return "copied";
}

typedef struct
{
    int key;
    const char *reason;
    Capture copy;
} Requested;

static int
compare_keys(const void *left, const void *right)
{
    int a = ((const Requested *)left)->key;
    int b = ((const Requested *)right)->key;
    return (a > b) - (a < b);
}

static Datum
collect(FunctionCallInfo fcinfo, bool witness)
{
    ArrayType *input = PG_GETARG_ARRAYTYPE_P(1);
    Snapshot snap = GetActiveSnapshot();
    Relation rel, idx;
    TupleDesc desc;
    IndexScanDesc scan;
    TupleTableSlot *slot;
    Oid idxoid;
    Datum *keys;
    bool *nulls;
    int count;
    ReturnSetInfo *result = (ReturnSetInfo *) fcinfo->resultinfo;
    char *identity;
    Requested *requested;
    ScanKeyData sk;

    /* This internal pilot bypasses executor ACL/RLS projection. No guest API. */
    if (!superuser() || RecoveryInProgress() || !XactReadOnly ||
        XactIsoLevel != XACT_READ_COMMITTED || !snap || snap->snapshot_type != SNAPSHOT_MVCC)
        ereport(ERROR, (errmsg("requires trusted primary read-only READ COMMITTED MVCC capture")));
    if (ARR_NDIM(input) > 1 || ArrayGetNItems(ARR_NDIM(input), ARR_DIMS(input)) > 256)
        ereport(ERROR, (errmsg("capture requires at most 256 scalar keys")));
    deconstruct_array_builtin(input, INT4OID, &keys, &nulls, &count);
    InitMaterializedSRF(fcinfo, MAT_SRF_USE_EXPECTED_DESC);
    rel = table_open(PG_GETARG_OID(0), AccessShareLock);
    desc = RelationGetDescr(rel);
    if (rel->rd_rel->relkind != RELKIND_RELATION || rel->rd_rel->relam != HEAP_TABLE_AM_OID ||
        rel->rd_rel->relpersistence != RELPERSISTENCE_PERMANENT || rel->rd_rel->relrowsecurity ||
        rel->rd_rel->relispartition || has_subclass(RelationGetRelid(rel)) ||
        (desc->natts != 2 && desc->natts != 3) || !attribute_ok(desc,0,INT4OID,"id") ||
        !attribute_ok(desc,1,TEXTOID,"value") || (desc->natts==3 && !attribute_ok(desc,2,TEXTOID,"padding")))
        ereport(ERROR, (errcode(ERRCODE_FEATURE_NOT_SUPPORTED), errmsg("unsupported receipt heap schema")));
    idxoid = RelationGetPrimaryKeyIndex(rel, false);
    if (!OidIsValid(idxoid))
        ereport(ERROR, (errcode(ERRCODE_FEATURE_NOT_SUPPORTED), errmsg("requires immediate primary key")));
    idx = index_open(idxoid, AccessShareLock);
    if (idx->rd_rel->relam != BTREE_AM_OID || idx->rd_index->indnkeyatts != 1 ||
        idx->rd_index->indkey.values[0] != 1 || !idx->rd_index->indisvalid ||
        get_index_column_opclass(idxoid, 1) != INT4_BTREE_OPS_OID)
        ereport(ERROR, (errcode(ERRCODE_FEATURE_NOT_SUPPORTED), errmsg("unsupported receipt index")));
    identity = psprintf("%u/%u/%u", rel->rd_locator.spcOid, rel->rd_locator.dbOid,
                        rel->rd_locator.relNumber);
    slot = table_slot_create(rel, NULL);
    scan = index_beginscan(rel, idx, snap, NULL, 1, 0);
    requested = palloc0(Max(count,1) * sizeof(Requested));
    for (int i = 0; i < count; i++)
    {
        if (nulls[i])
            ereport(ERROR, (errmsg("null lookup key")));
        requested[i].key = DatumGetInt32(keys[i]);
    }
    qsort(requested, count, sizeof(Requested), compare_keys);
    for (int i = 1; i < count; i++)
        if (requested[i-1].key == requested[i].key)
            ereport(ERROR, (errmsg("native capture requires distinct keys")));

    ScanKeyEntryInitialize(&sk, SK_SEARCHARRAY, 1, BTEqualStrategyNumber,
                           INT4OID, InvalidOid, F_INT4EQ, PointerGetDatum(input));
    index_rescan(scan, &sk, 1, NULL, 0);
    while (index_getnext_slot(scan, ForwardScanDirection, slot))
    {
        BufferHeapTupleTableSlot *bs = (BufferHeapTupleTableSlot *) slot;
        Requested lookup;
        Requested *target;
        Capture c;
        const char *reason;

        CHECK_FOR_INTERRUPTS();
        if (!TTS_IS_BUFFERTUPLE(slot) || !BufferIsValid(bs->buffer) ||
            BufferIsLocal(bs->buffer) || scan->xs_recheck)
            ereport(ERROR, (errcode(ERRCODE_FEATURE_NOT_SUPPORTED), errmsg("unsupported heap slot")));
        /* One-key diagnostic only. Never wait at the advisory gate inside a content lock. */
        if (witness)
        {
            if (count != 1)
                ereport(ERROR, (errmsg("gate requires one key")));
            DirectFunctionCall1(pg_advisory_xact_lock_int8, PG_GETARG_DATUM(2));
        }
        LockBuffer(bs->buffer, BUFFER_LOCK_SHARE);
        reason = copy_locked(rel, bs, snap, &lookup.key, &c);
        LockBuffer(bs->buffer, BUFFER_LOCK_UNLOCK);
        ExecClearTuple(slot);
        if (strcmp(reason,"copied") != 0 && strcmp(reason,"payload") != 0)
            ereport(ERROR, (errcode(ERRCODE_FEATURE_NOT_SUPPORTED),
                            errmsg("unresolved capture batch: %s", reason)));
        target = bsearch(&lookup, requested, count, sizeof(Requested), compare_keys);
        if (!target || target->reason)
            ereport(ERROR, (errcode(ERRCODE_FEATURE_NOT_SUPPORTED), errmsg("ambiguous lookup key")));
        target->reason = reason;
        if (strcmp(reason,"copied") == 0)
        {
            target->copy.tid = c.tid;
            target->copy.xmin = c.xmin;
            target->copy.xmax = c.xmax;
            target->copy.len = c.len;
            memcpy(target->copy.bytes, c.bytes, c.len);
        }
    }
    for (int i = 0; i < count; i++)
    {
        Requested *r = &requested[i];
        Datum values[9] = {0};
        bool absent[9] = {false, false, true, true, true, true, true, false, false};

        values[0] = Int32GetDatum(r->key);
        values[1] = CStringGetTextDatum(r->reason ? r->reason : "missing");
        if (r->reason && strcmp(r->reason,"copied") == 0)
        {
            values[2] = PointerGetDatum(cstring_to_text_with_len(r->copy.bytes,r->copy.len));
            values[3] = Int64GetDatum(ItemPointerGetBlockNumber(&r->copy.tid));
            values[4] = Int32GetDatum(ItemPointerGetOffsetNumber(&r->copy.tid));
            values[5] = Int64GetDatum(r->copy.xmin);
            values[6] = Int64GetDatum(r->copy.xmax);
            memset(absent+2, false, sizeof(bool)*5);
        }
        values[7] = CStringGetTextDatum(identity);
        values[8] = BoolGetDatum(r->reason != NULL);
        tuplestore_putvalues(result->setResult, result->setDesc, values, absent);
    }
    index_endscan(scan);
    ExecDropSingleTupleTableSlot(slot);
    index_close(idx, NoLock);
    table_close(rel, NoLock);
    return (Datum) 0;
}

Datum receipt_capture(PG_FUNCTION_ARGS) { return collect(fcinfo,false); }
Datum receipt_capture_gated(PG_FUNCTION_ARGS) { return collect(fcinfo,true); }
