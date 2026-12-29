# Writer document management: versions, compare/merge, assembly

The `document_management` specialized domain (`plugin/writer/specialized/document_management.py`,
delegate with `domain="document_management"`) exposes LibreOffice's document-management features that
have a deterministic headless path: local version history, document comparison, merging tracked
changes, inserting a file, and assembling master documents.

## What LibreOffice actually exposes

Probes on LibreOffice 26.8.4.1 (headless UNO) found **no version/compare UNO API on the document
model**: `uno.getTypeByName` reports `com.sun.star.document.XDocumentVersion`,
`XDocumentVersionSupplier`, and `XDocumentCompare` as unknown types, and a Writer document has no
`getVersions`/`compare`/`merge` methods. What does exist:

| Feature             | Working path                                                                                                     | Notes                                                                                                                                                                                                                                                                                                                                                                                                          |
| ------------------- | ---------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| List local versions | `com.sun.star.document.DocumentRevisionListPersistence.load(doc storage)`                                        | Returns `RevisionTag` rows (identifier, author, comment, timestamp). Empty for untitled documents and formats without version storage.                                                                                                                                                                                                                                                                         |
| Create a version    | `doc.storeSelf(VersionComment=...)`                                                                              | Saves in place and appends the snapshot (`Versions/VersionN` + `VersionList.xml` in an ODT package). Untitled documents fail (`NO_LOCATION` in the tool). The `Author` argument is accepted but the stored creator comes out empty in this build, so no author parameter is exposed; `VersionAuthor` is rejected as an unexpected media-descriptor parameter.                                                  |
| Open a version      | `loadComponentFromURL(url, Version=N)`                                                                           | Opens read-only. **An out-of-range `N` aborts soffice** (crash in `SfxMedium::GetStorage`), so the tools bounds-check against the listed revisions and never pass an invalid index to LibreOffice.                                                                                                                                                                                                             |
| Compare             | `.uno:CompareDocuments` dispatch (`URL`, `Version`, `NoAcceptDialog=True`)                                       | Runs headless, adds tracked changes to the current document as one undo step ("Compare Document"). The dispatch result is a diff flag, not a count; the tools report the redline-count delta. Comparing with the document's own path compares against the open document itself — use `version_index` for a stored snapshot.                                                                                    |
| Merge               | `.uno:MergeDocuments` dispatch (`URL`)                                                                           | Copies the source's pending insertions/deletions into the current document only when both share the same main text. When LibreOffice finds nothing to merge it opens a modal info dialog, so `document_merge` pre-checks (source has tracked changes; main texts equal ignoring insertions; redlines in the body only) and refuses before dispatching.                                                         |
| Insert file         | `.uno:InsertDoc` dispatch (`Name`)                                                                               | Inserts at the view cursor. The tool positions the cursor first (end/beginning/selection); with a selection the selected text is replaced. Dispatch can report success while inserting nothing for a bad file, so the source is pre-validated and the text length is checked after.                                                                                                                            |
| Master document     | `private:factory/swriter/GlobalDocument` + protected file-link `TextSection`s, saved with filter `writerglobal8` | Produces a real `.odm` (`application/vnd.oasis.opendocument.text-master`) whose sections link the subdocuments. Reopening lists the sections and links; their content materializes when LibreOffice updates links in the UI. `.uno:NewGlobalDoc` is **not** used: it splits the current document by outline level/style (with a file dialog when no `FileName` is given), it does not assemble existing files. |

## Tools

All tools are Writer-only (`UNSUPPORTED_DOC_TYPE` otherwise) and live in the `document_management`
domain; the domain also pulls in `tracking_list` so a compare/merge result can be inspected.

The three version tools also run on Impress documents (same storage mechanism, probed on
LibreOffice 26.8.4.1); compare/merge/file-insert/master assembly stay Writer-only.

- `document_version_list` — stored versions of the current document (1-based `index`, identifier,
  author, comment, timestamp).
- `document_version_create` (`comment`) — save in place and store a version snapshot. Needs a file
  location; read-only documents are refused.
- `document_version_open` (`version_index`) — open that version read-only in a new window; returns its
  `document_url`/`uid` entry. Out-of-range indexes return `VERSION_NOT_FOUND` without touching
  LibreOffice.
- `document_compare` — exactly one of `file_path`/`file_url` or `version_index`; lands the differences
  in the current document as tracked changes and reports `new_changes`.
- `document_merge` (`file_path`/`file_url`) — merge the source file's tracked changes into the current
  document; refused (`NO_MERGEABLE_CHANGES`, `TEXT_DIFFERS`, `UNSUPPORTED_MERGE_LAYOUT`) when a merge
  would find nothing.
- `document_insert_file` (`file_path`/`file_url`, `position` end/beginning/selection) — insert another
  Writer file's content into the current document.
- `document_create_master` (`path`, `subdocuments`, `title`, `overwrite`) — write a new `.odm` linking
  the subdocuments as protected sections `SubDoc1…N`. An existing target needs `overwrite=true`.

## Unsupported cases

- **Deleting a local version.** No UNO operation removes one: rewriting the revision list through
  `DocumentRevisionListPersistence.store` looks deleted until the next save, which rewrites the cached
  list from the document medium and resurrects it (probed). Deletion stays a LibreOffice dialog action
  (File > Versions).
- **CMIS server versions.** The document model implements `XCmisDocument`, but server-backed
  versions need a CMIS content/connection; not exposed.
- **Password-protected compare sources.** The dispatch takes a `Password` argument; the tools do not
  expose it.
- **Merge with tracked changes outside the body** (tables, frames, header/footer): the pre-check
  refuses rather than risk LibreOffice's modal "nothing to merge" dialog or a partial merge.
- **Editing a master document with agent tools.** A global document reports no `TextDocument`
  service, so `document_open` and the Writer tools reject `.odm` files (open them in LibreOffice).
  `document_create_master` only writes the assembly; it does not open it for editing.

## Tests

- Unit: `tests/writer/specialized/test_document_management.py` (version rows, bounds-checks that never
  reach dispatch/load, compare/merge guards, insert cursor placement, master section linking).
- UNO: `tests/writer/specialized/test_document_management_uno.py` (version create/list/open round-trip,
  compare by file and by version, merge of a tracked source, insert-at-end, master create/reload).
