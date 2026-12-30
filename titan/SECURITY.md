# TITAN Security Policy

## Status

TITAN is pre-alpha (0.1.0). **Do not use in production.** The
ownership checker is tested but has **not** been independently
audited; no memory-safety claim is made until M15 (see ROADMAP).

## Threat model (current)

- **Safe language subset:** the checker rejects use-after-move,
  writes through immutable bindings, and `ref` arguments that are not
  variables. The C backend nonetheless emits C; a checker bug becomes
  undefined behavior in native code, so the checker is treated as
  security-critical (its tests are the 0.1 evidence).
- **Runtime:** the C prelude allocates with malloc and never frees in
  0.1 (leak by design; long-running processes will grow RSS). Index
  and division checks trap with a clean runtime error instead of UB.
- **No unsafe surface yet:** there is no `unsafe` block, no FFI, and
  no raw pointers in TITAN 0.1. When `unsafe` lands (post-0.1), every
  block must document its invariants (mandate §5).
- **Crypto:** none. TITAN ships no cryptographic primitives; future
  crypto interop will call audited libraries, never hand-rolled code.
- **Dependencies:** the compiler depends only on Python's standard
  library and a system C compiler. Package management (signed
  artifacts, lockfiles, offline registry) is M10; until then there is
  no dependency-resolution attack surface because there are no
  external dependencies.

## Reporting

Report vulnerabilities privately to the repository maintainers (GitHub
Security Advisories on `yawi20844-coder/blood`, path `titan/`).
Include TITAN version, a minimal `.titan` reproducer, and the backend
(interpreter/native) used. Please do not open public issues for
security reports.

## Reproducible builds

Builds are deterministic given identical sources + compiler; the
bootstrap has no network access. Signed release artifacts are
planned for M15.
