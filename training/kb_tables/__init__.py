"""The knowledgebase-table head and the knowledgebase's word vectors (engine/kb_columns.py): the one writer of
engine/data/kb_table_head.{npz,json} and engine/data/kb_words/.

1. ``columns``: the head's training and held-out columns, drawn from the knowledgebase's own words (an export of
   knowledgebase."words") and from Wikidata's labels in other languages.
2. ``head`` (a GPU lease, ``job.sh head``): the head fitted on those columns and the judged columns of the training
   workbooks, scored on the development columns and the held-out multilingual ones.
3. ``vectors`` (a GPU lease a part, ``job.sh vectors places|others``): the bge-m3 vector of every distinct surface of
   the words export, int8 with a scale a row; ``vectors assemble`` writes engine/data's layout, a block of rows a table.
4. ``promote``: the head and the vectors into engine/data, pinned in weights_manifest.json at a published revision.

Every step writes outside engine/data (training/kb_tables/data/, gitignored) until ``promote``."""

TABLES = ("city", "country", "state", "administrative territorial entity", "neighborhood", "street", "human", "athlete",
          "musician", "politician", "musical group", "film", "song", "academic journal", "political party", "university",
          "school", "hospital", "bank", "restaurant", "car model", "taxon", "element")
NONE = "none"
CLASSES = (*TABLES, NONE)
