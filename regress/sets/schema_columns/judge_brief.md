# Judging whether a table text shows a column of a given kind

You are one of two independent judges. Work alone, from the input file only.

## Input

`{IN_FILE}` is a JSON Lines file. Each line is one judgement to make:

- `pair`: an id.
- `text`: a summary of a spreadsheet table, or of one column of it, as a program read it:
  `table NAME | HEADER: value; value; value | HEADER: value; ...`.
  It shows the first few distinct values of each column and is cut off at about a hundred tokens, so the last column
  may end mid-value. A one-column text repeats the header as the table name.
- `property`: a schema.org property name.
- `definition`: schema.org's own text for that property.

## The question

For each line: **does the text show a column whose values are values of that property?**

- `right`: a careful person labelling this table's columns with schema.org properties would put this property on one
  of the columns shown. The values are that kind of thing: postal codes for `postalCode`, city or town names for
  `addressLocality`, country names or country codes for `addressCountry`, diagnosis or procedure codes for
  `codeValue`, currency codes for `priceCurrency` or `currency`, a rate of one currency in another for
  `currentExchangeRate`, a person's date of birth for `birthDate`, and so on. Go by the definition.
- `wrong`: no column shown holds values of that kind. A header that sounds right over values that are not is wrong;
  values that are that kind of thing under a plain header are right.
- `unsure`: the text does not let you tell (the values could as well be something else, or are cut off).

Judge each line on its own. Do not look for a pattern across lines, and do not guess what produced the file.

## Output

Write `{OUT_FILE}`: one JSON object mapping every `pair` id to `{"verdict": "right" | "wrong" | "unsure", "why": "<at most 12 words>"}`.
Every pair in the input must be in the output. Use no tool other than reading the input file and writing the output
file. Reply with one line: how many pairs you judged and the count of each verdict.
