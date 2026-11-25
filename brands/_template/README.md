# Brand knowledge template

Each brand gets a folder `brands/<brand>/knowledge/` with one YAML file per area:
`positioning`, `philosophy`, `archetypes`, `collection`, `audience`.
`knowledge.schema.json` defines the shape, `example.yaml` is a starting point, and
`python validate.py brands/<brand>/knowledge` checks the files.

## Why YAML (and not Markdown or JSON)

- **Machine-readable and human-editable.** Python loads it in one line, and the owner can still read and correct it. JSON is just as machine-readable but harder for people to edit, and it has no comments.
- **Structured fields we can filter on.** `visibility: public|internal` lets an agent use approved public wording and keep internal guidance out of client copy. `sources` traces every fact back to the brand document. A Markdown file of prose can't be filtered like that.
- **Small records, ready for retrieval later.** Each entry is one self-contained fact with an id, which is the natural "chunk" when we add search (RAG).
- **Long prose still fits,** using `>-` for multi-line text.

## Rules

1. One fact per entry, with an id of the form `<area>.<name>`.
2. Every entry has `sources`.
3. Unknown facts are `null` with `open_questions`, never guessed.
4. `verbatim: true` only for the brand's exact approved wording.
