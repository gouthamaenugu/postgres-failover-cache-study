# Publish the engineering deep dive

For DEV Community, Hashnode, and Substack, start with the [publication-ready Markdown](engineering-deep-dive-blog-publish.md). It uses GitHub URLs for evidence and repository-relative PNGs for the three figures. For Medium, use the [Medium-ready edition](medium-article.md).

## DEV Community

In the Basic Markdown editor, paste this frontmatter followed by the article body below its first heading. The title field supplies the heading. Preview the draft before publishing. [DEV editor guide](https://dev.to/p/editor_guide)

```yaml
---
title: "Why Keeping External Caches Warm Across PostgreSQL Failover Is Harder (and Less Useful) Than You Think — MVCC xmax Traps, Gateway Fencing Bugs, and Real Trace Reality"
published: false
description: "PostgreSQL 18.7 failover witnesses and public cache traces expose visibility, fencing, and batching limits."
tags: postgres, databases, caching, distributedsystems
---
```

## Hashnode

For Hashnode's GitHub publishing action, put this frontmatter above the article body below its first heading. The action can upload the relative PNGs when the `diagrams/` directory travels with the Markdown. In the web editor, enter the title and tags in their fields and paste the body. [Hashnode publishing action](https://github.com/Hashnode/publish-github-action)

```yaml
---
title: "Why Keeping External Caches Warm Across PostgreSQL Failover Is Harder (and Less Useful) Than You Think — MVCC xmax Traps, Gateway Fencing Bugs, and Real Trace Reality"
slug: postgresql-failover-and-cached-point-reads
tags: postgresql, databases, caching, distributed-systems
saveAsDraft: true
---
```

## Medium

Use the [Medium-ready edition](medium-article.md). It has zero pipe tables, full raw PNG URLs for all four figures, and three Medium pull quotes.

Once the files are on `main`, open **Stories → Import a story** and paste the [GitHub article URL](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/docs/medium-article.md). If the import misses content, open the [raw Markdown](https://raw.githubusercontent.com/gouthamaenugu/postgres-failover-cache-study/main/docs/medium-article.md), paste it into a new draft, and apply the title, subtitle, pull quotes, and section breaks in the editor. Preview the code blocks, figure captions, and alt text, and upload the PNGs if they did not carry over. [Medium import guide](https://help.medium.com/hc/en-us/articles/214550207-Importing-a-post-to-Medium)

Recommended Medium Topics are **PostgreSQL**, **Distributed Systems**, **Caching**, **Database Engineering**, and **Systems Engineering**.

## Substack

Paste the article into a draft and insert the figures in order using the raw URLs once the files are on `main`. If the editor requires an upload, download each PNG first. Check that tables, code blocks, and image alt text survived the import in the draft preview.

| Figure | Raw PNG |
| --- | --- |
| Pending `DELETE` and raw `xmax` | [01-pending-delete-xmax.png](https://raw.githubusercontent.com/gouthamaenugu/postgres-failover-cache-study/main/docs/diagrams/01-pending-delete-xmax.png) |
| Creator commit beyond the promotion cut | [02-lost-creator-bracket.png](https://raw.githubusercontent.com/gouthamaenugu/postgres-failover-cache-study/main/docs/diagrams/02-lost-creator-bracket.png) |
| Detached-worker fencing | [03-detached-worker-fencing.png](https://raw.githubusercontent.com/gouthamaenugu/postgres-failover-cache-study/main/docs/diagrams/03-detached-worker-fencing.png) |

## Regenerate the figures

From the repository root, run `python3 -B docs/diagrams/render_diagrams.py` to rebuild the SVGs. On macOS, add `--png` to also export the benchmark at 2× using the same CoreSVG and ImageIO pipeline and PNG chunk filtering as Figures 1–3. [Source article](engineering-deep-dive-blog.md)
