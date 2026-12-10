"""PacePal assistant behaviour eval: sandboxes, a local Wrist Bridge, a headless host and graders.

Standard library only. The Wrist Bridge itself runs from the sibling Bridge checkout with that
checkout's own virtualenv; this package only talks to it over HTTP and reads its SQLite file.
"""
