"""The xuntu-backup@1 bundle: what goes into one and how one is merged back (#37).

  common.py       format constants, limits and entry rules, small file and SQLite helpers,
                  and the Export / Merge state the domains share
  paper_files.py  the files kept beside each paper: annotations, notes graph, parse output
  bundle.py       writing a bundle, and reading one back into this library
  registry.py     the domains, in the order an import merges them
  domains/        one module per part of a library: its tables, how to make, export and merge them
  tables.py       every SQLite table xuntu creates, and whether bundles and peer sync carry it
  inventory.py    what this library holds, what a partial bundle would weigh, relinking PDFs

`xuntu.data_migration` keeps the HTTP routes and the names callers imported from it before.
"""
