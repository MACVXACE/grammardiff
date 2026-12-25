# Security

Please report a vulnerability privately, through the [advisory form](https://github.com/MACVXACE/grammardiff/security/advisories/new). Do not open a public issue.

The latest release is supported.

## What to expect from the tool

- Schemas and file names may be untrusted. Control characters are escaped in text output, and the GitHub Action passes its inputs through environment variables only.
- Engines run in separate processes with time and memory limits. That contains crashes and hangs. It is not a sandbox.
- `module:Model` imports that module, which runs its code. Only use it on code you trust.

A wrong verdict from an engine is a bug in that engine. Please report it to that project.
