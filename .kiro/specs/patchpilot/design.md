# PatchPilot design

The development controller loads a content-pinned fixture and passes only bounded fixture context to OpenRouter. It admits a single arithmetic edit and runs frozen checks in separate offline Docker containers. The controller computes the verdict from typed worker evidence and writes the exact candidate diff and its report.

The full design, authorities, lifecycle, and retention policy are in the root specification.
