"""The admin screen: a second app on its own port, reachable on the tailnet only.

It has no key check, because reaching the port is the authorization. Nothing here may be
mounted on the public app. See docs/operations/admin-screen.md.
"""
