"""One module per part of a library a bundle carries; `registry.DOMAINS` runs them in order.

Each has `TABLES` (the tables it puts in db/tables.json), `ensure(db)` (make them),
`export(db, export)` (add its rows to `export.tables`) and `merge(db, merge)` (take a bundle's
rows inside the import transaction). A domain reads what earlier ones left on the shared state,
never another domain's module.
"""
