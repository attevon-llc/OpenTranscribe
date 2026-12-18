"""Plugins for sites that need a login before their media can be fetched.

``app.services.media_sources.protected_media_providers`` imports every module in this package the first time the registry is used.
A module registers a provider with a module-level ``provider`` object or with a
``get_provider()`` factory; when it defines both, ``provider`` wins and the factory is never
called. A module that defines neither is ignored.
"""
