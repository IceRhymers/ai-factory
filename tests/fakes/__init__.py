"""In-memory GitHub, Databricks and Omnigent servers behind httpx transports.

Each keeps state, so a test can apply, change the spec and plan again (D12).
They serve the calls aif's clients make, as the real services answer them, and
record every request.
"""
