# Repository conventions

- This repository contains independently installable MoviePilot V3 plugins under `plugins.v3/`.
- Use `qqqleonardo` as `plugin_author` and catalog `author` for every plugin. Set `author_url` to `https://github.com/qqqleonardo`.
- Keep each plugin's data, dependencies, source, and generated frontend assets independent. Do not publish or modify NAS settings without the user's request.
- Run the Python tests, frontend tests, and the affected plugin's frontend build before release. Keep catalog and Python plugin versions in sync.
- Default to preview/no-write behavior, honor configured library scope, preserve existing media, and never commit Cookies, tokens, or NAS-specific configuration.
