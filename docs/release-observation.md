# Local deployment observation

Source-only prerequisite for arthexis/gway-remote#1250 and #1251. There is
no production reader registration, installer change or backup authorization.
The reader deliberately does not implement the complete Remote writer schema.

A trusted coordinator must authenticate the owner, HOME, implementation and
installed revision independently of desired deployment state. Supply the
reviewed full commit, the local payload from release_preflight.archive and
its independently pinned release_evidence.payload_digest. Never construct
the reference from the tree being inspected. Use a short absolute monotonic
deadline and a new unpredictable 64-character lowercase hex challenge per
call. The coordinator must enforce an outer timeout for blocking IO.

Enter release_evidence.observe once in the owner process, retain its context
across all observations and use the yielded reader again at the boundary.
Do not wrap it in an exclusive deployment transaction. The existing shared
flock excludes managed writers without conferring the exclusive ancestor
authority used by install.sh --locked. Each read checks that exact descriptor
and the named lock. All observations expire on exit. Any exception, including
an exit failure, invalidates the entire series. No result can be cached as
evidence of inactivity.

The local checks cover active bytes and modes, link generation, activation
and renderer obligations, prune inventory and a renderer state sample.
Unknown staging, extra bytecode, unavailable systemd or a systemctl format
without an explicit Job=0 are unsupported and block observation. Validate
the renderer protocol against supported systemd versions before integration.
No installed probe is run. A stable running renderer is still a live process.

Tests cover the managed installer and prune CLI. Advisory flock cannot prove
that other versions, direct library callers, privileged publishers, detached
workers, external aliases or runtime writers cooperate. Separately establish
their identities, locks, service and lease boundaries, pending effects and
complete writer coverage before any admission design. No historical outcome
or cleanup is inferred.
