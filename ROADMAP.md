# Roadmap

What is deferred, and why. Each item says what it is and the reason it waits, was kept as an idea or was dropped.

## Planned

- **Try the proxy with the other clients for real**: DAVx5, then Thunderbird. Apple Calendar (macOS and iOS) works
  against a real hosted CalDAV source; the others are only covered through the protocol they use, and the `caldav`
  library (Home Assistant's) is driven end to end in the tests.
- **A web page to pick calendars with checkboxes** (planned for all Moonie proxies). Today the selection is written
  by hand in `config.yaml`, with `just calendars` to list what each source offers, and needs a restart.

### Minor

- **free-busy-query REPORT**: refused today (403). Clients fall back to reading the events.
- **Pin the image by digest in `compose.yml`**, not only by its version tag. A tag in the registry can be pushed
  again by anyone holding write access to the package, while a digest cannot change. It waits because the digest is
  only known once the release workflow has published the image, so `compose.yml` would need a commit after the tag
  (or the release would write it back); meanwhile the workflow never pushes a version twice, and `pull_policy:
  missing` keeps a host on the image it already pulled.

## Ideas

- **Read-only calendar subscriptions (webcal / ICS URLs) as sources**, beside CalDAV servers.
- **Digest authentication towards a source**, for a server that does not take Basic.

## Dropped

- **Writing back to a source**: the proxy is read-only by design; a client edits on the source itself.
- **Storing events**: the proxy is live, nothing is kept but the list of calendars for a few minutes.
- **Selecting a calendar by its display name**: a display name can be renamed, or shared by two calendars; the
  address segment is stable.
