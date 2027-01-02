# Local Ansible controller

The existing owner-scoped `deploy.sh` invokes the shared Ansibler local
playbook wrapper. The exact source revision is recorded in
`bootstrap/ANSIBLER.REVISION`; CI checks the committed files byte-for-byte
and validates the playbooks with that same Ansibler revision in an isolated
development environment. No installed Ansibler or connection to GitHub is
required to run the controller itself.

The Raspberry Pi 001 stock Debian 12 controller was observed as ARM64,
Python 3.11.2, ansible-core 2.14.18. Native playbook and galaxy imports
succeeded. Use the compatible installed controller; the wrapper reports
`source=installed` and its actual core version. A prepared offline,
hash-locked wheelhouse may be used only when no compatible controller is
available. Without the wheelhouse the launcher fails rather than downloading
or changing system packages. Existing application dependencies still follow
the application's playbook; this change does not claim an offline product
install.

The application retains its existing playbooks, locks, service operations
and CLI arguments. Full end-to-end Raspberry Pi installation is separate
from controller qualification and should be performed through the existing
approved deployment route.

## Provider registration migration (#1403 in GWay Remote)

The existing Ansibler controller migration and the root-owned MCP publication
path remain unchanged. As a preparatory step, the installer can obtain the
exact code-owned tools without invoking a provider or any LCD/sound action:

```sh
python3 -B scripts/gway/provider_descriptor.py
```

The output is a tool descriptor, not a complete Rust manifest or registration.
It preserves both execute classifications and all input constraints, including
the LCD duration bounds; do not remove schema constraints to fit a narrower
manifest validator. The next step is the shared, reviewed product-owned
`gway.remote.provider_register` module after the compatible registration
contract is ready. The current release-addressed entrypoint, publication
transaction, root ownership and existing rollback stay intact until qualified.
Do not write this descriptor into the current live provider directory.
