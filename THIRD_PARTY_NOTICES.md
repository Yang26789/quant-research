# Third-party notices

`worker-seccomp.json` is adapted from the [Moby seccomp default profile at seccomp/v0.2.1](https://github.com/moby/profiles/blob/seccomp/v0.2.1/seccomp/default.json). The local profile removes permissions for `socket`, `socketcall`, `socketpair`, and `io_uring` system calls. The adapted profile is distributed under [Apache License 2.0](licenses/Apache-2.0.txt). [Upstream license](https://github.com/moby/profiles/blob/seccomp/v0.2.1/LICENSE)
