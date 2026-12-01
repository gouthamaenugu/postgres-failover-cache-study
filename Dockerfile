FROM debian:bookworm-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc libc6-dev make bison flex perl zlib1g-dev zstd curl bzip2 \
    python3 python3-venv python3-pip ca-certificates && rm -rf /var/lib/apt/lists/*

ENV PG_BIN=/opt/pg18/bin PG_SRC=/opt/src/postgresql-18.7 PGEXT_DIR=/opt/pgext
ENV PATH=/opt/venv/bin:/opt/pg18/bin:$PATH PYTHONDONTWRITEBYTECODE=1
RUN mkdir -p /opt/src && cd /opt/src && \
    curl --fail --show-error --location --retry 3 -o pg.tar.bz2 \
      https://ftp.postgresql.org/pub/source/v18.7/postgresql-18.7.tar.bz2 && \
    echo '441dfae4280cae3e0425e5f876f80559fb0731c140f1aae22b3e5a54d0411bfd  pg.tar.bz2' | sha256sum -c - && \
    tar -xjf pg.tar.bz2 && rm pg.tar.bz2 && cd "$PG_SRC" && \
    ./configure --prefix=/opt/pg18 --without-icu --without-readline && \
    make -j"$(nproc)" && make install && \
    for ext in pageinspect pg_walinspect pg_buffercache pg_prewarm; do \
      make -C "contrib/$ext" install || exit 1; done && \
    echo /opt/pg18/lib > /etc/ld.so.conf.d/pg18.conf && ldconfig && \
    test "$("$PG_BIN/pg_waldump" --version)" = 'pg_waldump (PostgreSQL) 18.7'

RUN python3 -m venv /opt/venv && pip install --no-cache-dir 'psycopg[binary]==3.2.13'
WORKDIR /opt/artifact
COPY . .
RUN ALLOW_LINUX_BUILD=1 ./01-mvcc-visibility-traps/c-extensions/build_ext.sh && \
    useradd --create-home runner
USER runner
CMD ["./reproduce.sh", "--offline"]
