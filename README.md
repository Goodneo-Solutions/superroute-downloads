# Superroute downloads

Installers of the Superroute apps. The [Download Center](https://admin.superroute.ca/download) links here.

- **Installers** are attached to the [releases](https://github.com/Goodneo-Solutions/superroute-downloads/releases), one release per app and version (`superassist-0.1.5`).
- **`catalog.json`** lists every published file with its release, size and SHA-256, and the update manifests of the apps.
- **`public/downloads/`** holds the update manifests, signatures and `SHA256SUMS.txt` files.

Source code is not in this repository. SuperRemote is open source: [Goodneo-Solutions/SuperRemote](https://github.com/Goodneo-Solutions/SuperRemote) (AGPL-3.0).

## Publishing

Each app's release script writes its files into `public/downloads/<app>/` of a checkout of this repository. Then:

```
tools/publish.py <app> --dry-run
tools/publish.py <app>
tools/publish.py --check
```

The tool uploads new files to the release first and then pushes the manifests and `catalog.json` in one commit. A published file is never replaced; the same name with other content goes to a release of its own (`-r2`). `superprinter` covers the files directly in `public/downloads` and `superprinter-android`.
