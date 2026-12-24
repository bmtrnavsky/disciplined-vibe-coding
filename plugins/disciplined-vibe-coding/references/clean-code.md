# Clean-code rules

For anyone writing or reviewing code: builder, worker or reviewer. This is the
only copy. Other files point here.

1. **A name says what it holds.** If you cannot tell from that line alone,
   rename it. `rows` says little; `unpaid_invoices` says it. A yes/no value
   reads like a statement: `spec_is_locked`, not `ok`. One thing has one name
   everywhere, function names and fixed numbers included. Saved field names,
   flags and other names outsiders rely on stay; explain them once instead.
2. **A function over 60 lines is split, or says why not.** Split it into steps
   whose names tell the story. If one long read is clearer, put
   `# Long because: <reason>` inside it.
3. **Comments give the reason.** Say why, not what the next line does. No
   private tags such as "fix B": the next reader does not have your list. If
   odd behavior is kept on purpose, say so where it happens.
4. **Fixes and cleanup never share a commit.** A reviewer has to see which
   change alters behavior. If cleanup turns up a bug, leave it and report it.
5. **Before removing or renaming something, search for everything that uses
   it,** including tests, scripts and docs. If you cannot search, or cannot
   tell what a value means, keep the name and say so.
6. **When a bug is fixed, check sibling projects for the same bug** and report
   what you find. Report it; do not fix it there without being asked.
7. **A test must be able to fail.** Show it failing before the fix. Treat an
   unexpected skip as a failure.

## Example

```python
def proc(d, f):  # fix B
    r = []
    for x in d:
        if x["t"] > f and not x["p"]:
            r.append(x)
    return r
```

```python
def unpaid_invoices_over(invoices, minimum_total):
    """The invoices still to be paid that are worth chasing."""
    return [invoice for invoice in invoices
            if invoice["t"] > minimum_total and not invoice["p"]]
```

`"t"` and `"p"` stay: they are saved field names, and renaming those breaks
every file that already uses them. Say what they mean once, where the data is
defined.

## The checker

`python scripts/dvc_cleancode.py --since <commit>` looks at new or changed
Python functions only, for four things: over 60 lines with no `Long because:`
comment, names of one or two letters, no description, and private tags such as
"fix B". An unattended run does the same for whatever its Build changed and
puts the findings in the run report.

- **It is advice.** It never changes a gate result or an exit code.
- **It cannot tell whether a name is clear.** The reviewer does that by
  reading. No findings is not a pass.
- **It says "not checked" for other languages,** and for Python it cannot read
  or that is too much to look at. Apply the rules by hand there. Code outside
  functions, libraries (`venv`, `node_modules`) and plain documents or data are
  not looked at.
- **It allows** `i`, `j`, `k` as loop counters, `_`, `id`, `ip`, and any short
  name inside a one-line comprehension or lambda. Tests, nested functions,
  `__special__` methods and functions with one statement need no description.
