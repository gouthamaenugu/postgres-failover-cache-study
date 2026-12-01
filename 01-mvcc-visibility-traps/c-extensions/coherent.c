/* Restricted PG 18.7 main-fork reader. The witness entry is never installed
 * on a serving connection as an alternate implementation. */
#include "postgres.h"
#include "fmgr.h"
#include "funcapi.h"
#include "access/table.h"
#include "catalog/pg_am_d.h"
#include "catalog/pg_inherits.h"
#include "catalog/pg_namespace_d.h"
#include "catalog/pg_class_d.h"
#include "catalog/pg_type_d.h"
#include "miscadmin.h"
#include "storage/bufmgr.h"
#include "utils/acl.h"
#include "utils/array.h"
#include "utils/builtins.h"
#include "utils/lsyscache.h"
#include "utils/pg_lsn.h"
#include "utils/rel.h"
#include "utils/wait_event.h"
#include <dlfcn.h>

#if PG_VERSION_NUM != 180007
#error "qualify only on PG18.7"
#endif
PG_MODULE_MAGIC;
PG_FUNCTION_INFO_V1(coherent_pages);
PG_FUNCTION_INFO_V1(coherent_witness);
PG_FUNCTION_INFO_V1(coherent_image);

Datum
coherent_image(PG_FUNCTION_ARGS)
{
    Dl_info image;
    if (!dladdr((void *) coherent_image, &image))
        elog(ERROR, "could not identify loaded module");
    PG_RETURN_TEXT_P(cstring_to_text(image.dli_fname));
}

static Relation
open_target(FunctionCallInfo fcinfo)
{
    Oid id = PG_GETARG_OID(1);
    Relation rel = table_open(id, AccessShareLock);
    TupleDesc desc = RelationGetDescr(rel);

    if (object_aclcheck(NamespaceRelationId, PG_PUBLIC_NAMESPACE, GetUserId(), ACL_USAGE) != ACLCHECK_OK ||
        object_aclcheck(RelationRelationId, id, GetUserId(), ACL_SELECT) != ACLCHECK_OK)
        ereport(ERROR, (errcode(ERRCODE_INSUFFICIENT_PRIVILEGE), errmsg("fixture SELECT required")));
    if (RelationGetNamespace(rel) != PG_PUBLIC_NAMESPACE ||
        id != get_relname_relid("items", PG_PUBLIC_NAMESPACE) ||
        rel->rd_locator.spcOid != PG_GETARG_OID(2) ||
        rel->rd_locator.dbOid != PG_GETARG_OID(3) ||
        rel->rd_locator.relNumber != PG_GETARG_OID(4) ||
        rel->rd_rel->relkind != RELKIND_RELATION || rel->rd_rel->relam != HEAP_TABLE_AM_OID ||
        rel->rd_rel->relpersistence != RELPERSISTENCE_PERMANENT || rel->rd_rel->relrowsecurity ||
        rel->rd_rel->relispartition || has_subclass(id) || desc->natts != 2 ||
        TupleDescAttr(desc,0)->atttypid != INT4OID || TupleDescAttr(desc,1)->atttypid != TEXTOID ||
        TupleDescAttr(desc,1)->attstorage != TYPSTORAGE_PLAIN ||
        !TupleDescAttr(desc,0)->attnotnull || !TupleDescAttr(desc,1)->attnotnull ||
        TupleDescAttr(desc,0)->attisdropped || TupleDescAttr(desc,1)->attisdropped ||
        strcmp(NameStr(TupleDescAttr(desc,0)->attname),"id") ||
        strcmp(NameStr(TupleDescAttr(desc,1)->attname),"value") ||
        !OidIsValid(RelationGetPrimaryKeyIndex(rel, false)))
        ereport(ERROR, (errcode(ERRCODE_FEATURE_NOT_SUPPORTED), errmsg("unenrolled heap")));
    return rel;
}

static Datum
inspect_pages(FunctionCallInfo fcinfo, bool witness)
{
    ReturnSetInfo *rs = (ReturnSetInfo *) fcinfo->resultinfo;
    ArrayType *arr = PG_GETARG_ARRAYTYPE_P(0);
    Datum *blocks;
    bool *nulls;
    int count;
    uint32 event = witness ? WaitEventExtensionNew("CoherentWitness") : 0;
    Relation rel;
    BlockNumber size;

    if (ARR_NDIM(arr) != 1 || ARR_DIMS(arr)[0] > (witness ? 1 : 256))
        ereport(ERROR, (errcode(ERRCODE_INVALID_PARAMETER_VALUE), errmsg("bounded one-dimensional batch required")));
    deconstruct_array_builtin(arr, INT4OID, &blocks, &nulls, &count);
    for (int i=0; i<count; i++)
        if (nulls[i] || (i && DatumGetInt32(blocks[i]) <= DatumGetInt32(blocks[i-1])))
            ereport(ERROR, (errcode(ERRCODE_INVALID_PARAMETER_VALUE), errmsg("sorted distinct blocks required")));
    InitMaterializedSRF(fcinfo, MAT_SRF_USE_EXPECTED_DESC);
    rel = open_target(fcinfo);
    size = RelationGetNumberOfBlocks(rel);
    for (int i=0; i<count; i++)
    {
        int32 b = DatumGetInt32(blocks[i]);
        Datum row[3] = {Int32GetDatum(b), 0, 0};
        bool missing[3] = {false,true,true};
        if (b >= 0 && (BlockNumber)b < size)
        {
            Buffer buf = ReadBufferExtended(rel, MAIN_FORKNUM, (BlockNumber)b, RBM_NORMAL, NULL);
            XLogRecPtr first, last;
            LockBuffer(buf, BUFFER_LOCK_SHARE);
            first = last = BufferGetLSNAtomic(buf);
            if (witness)
            {
                /* Diagnostic only: already pinned and share-locked. Ordinary SQL
                 * can hint under a shared lock. No nested SQL or heavyweight lock. */
                pgstat_report_wait_start(event);
                for (int j=0; j<3000 && first==last; j++)
                {
                    pg_usleep(1000L);
                    last = BufferGetLSNAtomic(buf);
                }
                pgstat_report_wait_end();
            }
            UnlockReleaseBuffer(buf);
            row[1] = LSNGetDatum(first);
            row[2] = LSNGetDatum(last);
            missing[1] = missing[2] = false;
        }
        tuplestore_putvalues(rs->setResult, rs->setDesc, row, missing);
    }
    table_close(rel, AccessShareLock);
    return (Datum) 0;
}
Datum coherent_pages(PG_FUNCTION_ARGS) {return inspect_pages(fcinfo, false);}
Datum coherent_witness(PG_FUNCTION_ARGS) {return inspect_pages(fcinfo, true);}
