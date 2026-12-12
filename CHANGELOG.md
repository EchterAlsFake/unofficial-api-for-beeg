# Changelog

## 1.8.0 - 2026-12-12

- Browse saved videos by tag with `Account.get_collections()` and `SavedCollection.videos()`.
- Browse followed performers and studios with `Account.get_subscriptions()`, resolve public profiles with `Client.get_creator()`, and iterate their videos.
- Verify, copy and clear account sessions. Video listings now include available titles, durations and publication dates.

## 1.7.6 - 2026-11-26

- Sign in with a Beeg browser session to read saved, liked, and Watch Later videos, the Following feed, and followed creators.
- Use `eaf-base-api>=4.3.0` for account pagination.

## 1.7.5 - 2026-11-14

- Preserve typed owner and person tags separately from the existing flattened author/tags fields.

## 1.7.4 — 2026-10-27

- Accept video IDs, links without a scheme, and video links copied from tag pages without losing the video key.
- Expose author, tags, thumbnails and publication dates from the API response.
- Report missing or malformed metadata as NotFound instead of failing with an indexing error.
- Handle missing batch files and output directories more gracefully in the CLI.
- Use the published `eaf-base-api>=4.2.5` dependency.

