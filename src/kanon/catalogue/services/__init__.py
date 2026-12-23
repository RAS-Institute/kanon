"""Use cases of the catalogue: import a bundle, sign off a record, publish a version.

Each service checks the acting user's right to act itself, and records an audit event in the
same transaction as the change it makes.
"""
