# Lists of items, and checks between boxes

Simple words first. Two features:

1. **Nested lists** — a box that holds a list of items, like
   `items: list[Item]`. Each item has its own boxes.
2. **Cross-field checks** — rules that two boxes must agree, like
   "the new `risk_tier` must match the locked `score`".

A runnable sample is in
[examples/nested-cross-field/](../examples/nested-cross-field/):
forms, records, evidence, offline answers, and an approved plan.

```bash
cd examples/nested-cross-field
fieldlock migrate --plan plan.yaml --v1 schemas:OrderV1 --v2 schemas:OrderV2 \
  --input records.jsonl --evidence evidence.jsonl \
  --fixtures fixtures.json \
  --output migrated.jsonl --dead-letter dead-letter.jsonl \
  --provenance provenance.jsonl
```

## Lists of items

Old form:

```python
class ItemV1(BaseModel):
    id: str
    name: str
    price: float

class OrderV1(BaseModel):
    customer: str
    items: list[ItemV1]
```

New form adds one box inside each item:

```python
class ItemV2(BaseModel):
    id: str
    name: str
    price: float
    discount: float | None = None   # new box, inside each item
```

### Two kinds of path

- **Template path** `items[].discount` — the `discount` box of
  *every* item. Schemas, diffs, and plans use template paths.
- **Concrete path** `items[id=a].discount` — the `discount` box of
  the one item whose `id` is `a`. Extraction requests and provenance
  notes use concrete paths.

So the extractor is asked, per item: "fill `items[id=a].discount`",
"fill `items[id=b].discount`". Answers are matched to items **by
key, never by position**. If answers come back in a different order,
nothing gets mixed up. The output list keeps the old record's item
order — the extractor cannot reorder your items.

### The plan declares the key

```yaml
list_migrations:
- path: items
  key: id
  added_items: abstain
  removed_item_keys: []
  removed_items_acknowledged: false
```

- `path` — the list box.
- `key` — the item box that identifies an item, here `id`.
  A generated plan guesses `id` only when an `id` box exists.
  Otherwise the key is left blank, and the plan cannot run
  item-level extraction until a human declares the key.
  In-place copy rules (rename, type widening, default, approved
  removal of an item box) do not need a key; they run per item
  where the item already sits.
- The key box itself is identity. A plan that tries to extract or
  drop `items[].id` is rejected. Duplicate keys, or an item with a
  blank key, send the record to the dead-letter file.
- Unchanged item boxes stay **locked**, checked item by item.
  The extractor is never asked about them, and an answer that tries
  to write one is rejected.

### Added items: abstain, or extract whole new items

What if the evidence mentions an item that is not in the old record?

- `added_items: abstain` (the default for an existing list):
  the extractor is **not** asked to find new items. Items that only
  appear in the evidence are not added. This is explicit, not an
  accident: membership of the list stays locked.
- `added_items: extract_all`: the extractor is asked one extra
  question, the discovery path `items[]`, meaning "complete **new**
  items only, not items already in the record". Each returned item
  must fit the new item form, must carry its key, and must not reuse
  an existing item's key — returning an existing item fails the
  record, because existing items are locked. New items are appended
  after the existing ones, each with a provenance note. Abstaining,
  or returning an empty list, adds nothing and passes.

A brand-new list in the new form gets `added_items: extract_all` in
the generated plan, because its items can only come from evidence.

### Removed items need approval

Existing items are never removed by extraction. There are only two
approved ways to remove:

1. **Remove named items** in the plan. This is destructive, so it
   needs the acknowledgement flag:

   ```yaml
   list_migrations:
   - path: items
     key: id
     added_items: abstain
     removed_item_keys: [b]
     removed_items_acknowledged: true
   ```

   Without `removed_items_acknowledged: true`, plan validation
   refuses to run. Removed items get a provenance note and are
   exempt from locked checks — dropping them was the approved change.
2. **Remove an item box, or the whole list**, through the normal
   diff: `items[].legacy` removed becomes a drop operation that
   also needs destructive acknowledgement, and then runs per item.

### What is still not supported: discriminated unions

A box that can be one of several item types — for example
`pets: list[Cat | Dog]` with a `kind` discriminator — is **not**
migrated yet. The diff reports it as unsupported, with the reason
stated, and the plan blocks. It never guesses which type an item is.

Roadmap for unions, when it is built: snapshot each variant's boxes
under the discriminator value (`pets[kind=cat].meows`), match items
by key *and* discriminator, lock boxes shared by both forms, fill
only new variant boxes, and treat a discriminator change as a
human decision, never a copy rule.

Interview answer, in one breath: "Lists of one item type are
supported today — items matched by a declared key, locked boxes
checked per item, new boxes filled per item, added items only when
the plan opts in, removed items only with destructive approval.
Discriminated unions are deliberately unsupported for now: the diff
flags them instead of guessing, and the design to add them is
variant paths keyed by the discriminator value, reusing the same
key-matching engine."

## Cross-field checks

A new box can be individually valid but wrong next to a locked box.
Example: the extractor fills `risk_tier: low`, but the locked
`score` is 42. Each box fits the form. Together they disagree.

The plan can declare checks. Like copy rules, plans may only name
rules from a fixed registry, with plain data parameters. No free
code in YAML, ever.

```yaml
cross_checks:
- name: risk-tier-matches-score
  rule: range_consistent
  fields: [risk_tier, score]
  params:
    ranges:
      high:   {lt: 50}            # high   when score < 50
      medium: {gte: 50, lt: 80}   # medium when 50 <= score < 80
      low:    {gte: 80}           # low    when score >= 80
  severity: error
```

Checks run **after the merge**, on the finished record:

- `severity: error` — the record goes to the dead-letter file with
  the reason, for example:
  `cross-check 'risk-tier-matches-score' (range_consistent): risk_tier='low' needs score >= 80, but score=42`
- `severity: warning` — the record passes, a provenance note is
  written, and the run report counts it (`cross_check_warnings` in
  the manifest; the wizard prints it too).

Checks and list policies are part of the approval fingerprint.
Editing one after approval cancels the approval, like any other
plan edit. Unknown rules, unknown fields, bad parameters, and bad
severities are rejected when the plan is validated — before any
record runs.

### The five rules

Field order matters. "Blank" means missing, null, empty text, or
an empty list. A blank new box usually passes: leaving a box blank
for lack of proof must not fail the record.

| Rule | Fields | Params | Passes when |
|---|---|---|---|
| `equals_locked` | `[new, locked]` | none | new equals locked, or new is blank |
| `not_equals_locked` | `[new, locked]` | none | new differs from locked, or new is blank |
| `implies_blank` | `[trigger, other]` | `{equals: X}` | trigger is not X, or other is blank |
| `range_consistent` | `[category, number]` | `{ranges: {tier: {gt/gte/lt/lte}}}` | number fits the category's declared range; blank on either side passes; an undeclared category fails |
| `consistent_with` | `[a, b]` | `{allowed: [[a1, b1], ...]}` | the pair is in the allowed list, or either side is blank |

Examples:

```yaml
cross_checks:
- name: country-code-agrees
  rule: equals_locked
  fields: [country_code, country]     # new code must equal locked country
  severity: error
- name: open-means-not-closed
  rule: implies_blank
  fields: [status, closed_reason]
  params: {equals: open}              # open => closed_reason must be blank
  severity: warning
- name: country-currency-pair
  rule: consistent_with
  fields: [country, currency]
  params: {allowed: [[IN, INR], [US, USD]]}
  severity: error
```

Checks can also live inside list items, when both boxes belong to
the same list. They then run once per item, and warnings name the
item, like `items[id=a].tier`:

```yaml
- name: item-tier-matches-price
  rule: range_consistent
  fields: [items[].tier, items[].price]
  params: {ranges: {high: {lt: 20}, low: {gte: 20}}}
  severity: warning
```

### Python API

```python
result = migrate(
    old=OrderV1, new=OrderV2,
    records="records.jsonl", evidence="evidence.jsonl",
    out_dir="fieldlock-out", approved_by="your-name",
    provider="azure", provider_max_calls=200,
    cross_checks=[{
        "name": "risk-tier-matches-score",
        "rule": "range_consistent",
        "fields": ["risk_tier", "score"],
        "params": {"ranges": {"high": {"lt": 50},
                              "medium": {"gte": 50, "lt": 80},
                              "low": {"gte": 80}}},
        "severity": "error",
    }],
    # Optional: override the generated list policy by path.
    list_migrations=[{"path": "items", "key": "id",
                      "added_items": "extract_all"}],
)
print(result["cross_check_warnings"], result["added_items"])
```

The plain-English plan summary shows cross-field checks and list
policies before approval, with counts. The verify step also
re-checks locked item boxes by key and recounts cross-field
warnings and errors on the written outputs.

## Honest limits of these two features

- Item identity needs a stable key box. Lists whose items have no
  identity can still use in-place copy rules and defaults, but not
  per-item extraction.
- Added-item discovery asks for complete new items in one answer.
  It does not re-check list membership: existing items are never
  removed or reordered by the extractor.
- Cross-field checks judge agreement; they never fix a value.
  An error means a human or a better extraction must resolve it.
- Discriminated unions and recursive models remain unsupported and
  are reported, not guessed.
