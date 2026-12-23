Backup policy
=============

This policy applies to every system the <span>operations</span> team runs.

<div class="note">An HTML block that is dropped.</div>

## Scope

Systems in the data centre.

### Restore testing

#### Quarterly tests

Restores are tested every quarter
on a copy of production.

- Pick one system at random.
- Restore it to the test network.
  - Compare checksums.

| Step | Owner |
|------|-------|
| Restore | Operations |
| Verify | Security |

```
restore --verify nightly
```

Retention
---------

Copies are kept for `30` days.
