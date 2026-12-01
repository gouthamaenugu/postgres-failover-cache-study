# Third-party notices

## PostgreSQL

The image builds PostgreSQL 18.7, its contrib modules and the stock `pg_waldump` utility. The C modules compile against its server headers. The bounded frontend includes the stock `pg_waldump.c` translation unit and links the matching frontend objects. PostgreSQL is distributed under the PostgreSQL License. [PostgreSQL license](https://www.postgresql.org/about/licence/)

PostgreSQL Database Management System
(also known as Postgres, formerly known as Postgres95)

Portions Copyright (c) 1996-2026, PostgreSQL Global Development Group

Portions Copyright (c) 1994, The Regents of the University of California

Permission to use, copy, modify, and distribute this software and its
documentation for any purpose, without fee, and without a written agreement
is hereby granted, provided that the above copyright notice and this
paragraph and the following two paragraphs appear in all copies.

IN NO EVENT SHALL THE UNIVERSITY OF CALIFORNIA BE LIABLE TO ANY PARTY FOR
DIRECT, INDIRECT, SPECIAL, INCIDENTAL, OR CONSEQUENTIAL DAMAGES, INCLUDING
LOST PROFITS, ARISING OUT OF THE USE OF THIS SOFTWARE AND ITS
DOCUMENTATION, EVEN IF THE UNIVERSITY OF CALIFORNIA HAS BEEN ADVISED OF THE
POSSIBILITY OF SUCH DAMAGE.

THE UNIVERSITY OF CALIFORNIA SPECIFICALLY DISCLAIMS ANY WARRANTIES,
INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY
AND FITNESS FOR A PARTICULAR PURPOSE.  THE SOFTWARE PROVIDED HEREUNDER IS
ON AN "AS IS" BASIS, AND THE UNIVERSITY OF CALIFORNIA HAS NO OBLIGATIONS TO
PROVIDE MAINTENANCE, SUPPORT, UPDATES, ENHANCEMENTS, OR MODIFICATIONS.

## Twitter cache traces

The anonymized cache traces and their documentation are from Twitter's `twitter/cache-trace` release, licensed under Creative Commons Attribution 4.0 International (CC-BY-4.0). Juncheng Yang, Yao Yue and K. V. Rashmi describe the workloads in *A large scale analysis of hundreds of in-memory cache clusters at Twitter*, OSDI 2020. [Dataset](https://github.com/twitter/cache-trace) · [Paper](https://www.usenix.org/conference/osdi20/presentation/yang) · [License](https://creativecommons.org/licenses/by/4.0/)

The tools fetch 4 MiB per selected cluster on demand with an HTTP Range GET from the CMU PDL mirror. They verify SHA-256 for the compressed prefix and the decoded record sequence. This artifact distributes hashes, derived counts and replay scores. Trace blobs stay outside the repository.

## Apache Geode

Apache Geode 2.0.3, an Apache Software Foundation project, supplied the optional external cache in the original comparison. Apache Geode is licensed under Apache-2.0. The reproduction services use the released aggregate ledgers for that arm. [Apache Geode](https://geode.apache.org/) · [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0)
