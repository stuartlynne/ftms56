# Project website

GitHub Pages publishes `https://ftms.wimsey.dev` from pushes to `develop`.
The home page comes from `README.md`; the build also renders the installation
guide, public documentation and architecture diagrams. Mermaid renders in the
browser. Only the explicitly selected Markdown pages and `docs/images` are
copied into `_site`; application files, configuration and recordings are excluded.

Build locally with:

```sh
python -m pip install -r pages/requirements.txt
python pages/build.py
python -m http.server --directory _site 8000
```

The Pages setting must use GitHub Actions and the custom domain `ftms.wimsey.dev`.
DNS: CNAME `ftms.wimsey.dev` → `stuartlynne.github.io` (DNS-only).
GitHub supplies the HTTPS certificate; enforce HTTPS when it is available.
