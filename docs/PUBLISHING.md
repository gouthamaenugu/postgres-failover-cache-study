# Publish the engineering deep dive

Start with the [publication-ready Markdown](engineering-deep-dive-blog-publish.md). It uses GitHub URLs for evidence and repository-relative PNGs for the three figures. For an external editor, replace the image targets with the hosted URLs below or upload the PNGs and use the editor's image links.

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

## Medium and Substack

Paste the article into a draft and insert the figures in order using the raw URLs once the files are on `main`. If the editor requires an upload, download each PNG first. Check that tables, code blocks, and image alt text survived the import in the draft preview.

| Figure | Raw PNG |
| --- | --- |
| Pending `DELETE` and raw `xmax` | [01-pending-delete-xmax.png](https://raw.githubusercontent.com/gouthamaenugu/postgres-failover-cache-study/main/docs/diagrams/01-pending-delete-xmax.png) |
| Creator commit beyond the promotion cut | [02-lost-creator-bracket.png](https://raw.githubusercontent.com/gouthamaenugu/postgres-failover-cache-study/main/docs/diagrams/02-lost-creator-bracket.png) |
| Detached-worker fencing | [03-detached-worker-fencing.png](https://raw.githubusercontent.com/gouthamaenugu/postgres-failover-cache-study/main/docs/diagrams/03-detached-worker-fencing.png) |

After changing a Mermaid sequence, run `python3 -B docs/diagrams/render_diagrams.py` from the repository root. Export the refreshed SVGs to PNG at 2× scale and strip image metadata before saving. [Source article](engineering-deep-dive-blog.md)
