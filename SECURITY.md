# Security Policy

## Supported versions

Security fixes are made on the latest release line.

| Version | Supported |
| --- | --- |
| 0.5.x | Yes |
| 0.4.x and older | No |

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub's **Report a vulnerability** button on this repository's Security tab (Private Vulnerability Reporting). Do not open a public issue for a security problem.

Include the version or commit, operating system, exact steps to reproduce, the impact, and any relevant logs with tokens, credentials, and personal data removed.

You can expect an acknowledgement within 3 business days and an initial assessment within 7 business days. Please allow time for a fix and coordinated disclosure before publishing details.

## Scope

In scope: the plugin code, the DVC consent store, approval cards, `/consents`
picker, the opt-in Hermes Desktop notifier (`desktop/plugin.js`) and its
read-only waiting-requests route (`dvc_desktop_routes.py`, which cannot approve,
deny, or revoke), reviewer packet selection and withholding, the local desktop
approval prompt, and the optional start/done hooks in this repository.

Notes on the consent queue and desktop notifier: when `dvc_run.py` stops for
`NEEDS CONSENT` because a repo or destination is unapproved, it writes only a
waiting request (never a grant) and reuses any already-waiting request for the
same repo and destination; `dvc_consent.py request` does the same.
`desktop/plugin.js` ships disabled by default (`defaultEnabled: false`) until
the user enables it in Hermes Desktop (**Hermes Market → Plugins** or
**Capabilities → Plugins**). Windows OS notifications have no action buttons;
clicking the notification opens the `/consents` prompt in the focused chat
rather than approving directly.

Out of scope: vulnerabilities in third-party dependencies or reviewer model providers, and attacks that require the user's own machine or accounts to already be compromised.
