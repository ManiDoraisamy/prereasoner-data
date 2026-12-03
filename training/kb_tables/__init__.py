"""The typed column head and the knowledgebase's word vectors (engine/kb_columns.py): the one writer of
engine/data/kb_table_head.{npz,json} and engine/data/kb_words/.

1. ``typed_real`` and ``typed_columns``: the head's columns, several of the knowledgebase's user-defined types to a
   column (55: its 54 and the state table's own; the head in engine/data, fitted before, has the 54), each label
   supported by the items its cells name: columns drawn from each type's items and best-known
   items, the knowledgebase's own words, WikiTableQuestions' training tables read by the article each cell links to,
   and the judged columns of the training workbooks; ``typed_audit`` reads every row before any lease. The frozen
   test sets are regress/sets/kb_types.
2. ``typed_head`` (a GPU lease, ``typed_lease``): one sigmoid per type on bge-m3's vector of a column's text and each
   type's cut (``cuts``); ``typed_eval`` scores it against the frozen sets.
3. ``vectors`` (a GPU lease a part, ``job.sh vectors places|others``): the bge-m3 vector of every distinct surface of
   the words export, int8 with a scale a row; ``vectors assemble`` writes engine/data's layout, a block of rows a table.
4. ``promote``: the head and the vectors into engine/data, pinned in weights_manifest.json at a published revision.

Every step writes outside engine/data (training/kb_tables/data/, gitignored) until ``promote``."""

# The knowledgebase's 23 tables of words the judges of the training workbooks were asked about (typed_columns: a column
# they judged none says no only of these; typed_eval: the real-workbook gate is read on these).
TABLES = ("city", "country", "state", "administrative territorial entity", "neighborhood", "street", "human", "athlete",
          "musician", "politician", "musical group", "film", "song", "academic journal", "political party", "university",
          "school", "hospital", "bank", "restaurant", "car model", "taxon", "element")
