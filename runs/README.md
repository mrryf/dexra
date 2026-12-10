# Runs

One JSON file per run of a flow, named `<run id>.json`. A run manifest records
what the run was limited to, the query it sent (without any key), what it
found and wrote, the commit it started from and the models the subagent files
name.

The manifest is written by `scripts/run_manifest.py` in the last step of a
flow.
