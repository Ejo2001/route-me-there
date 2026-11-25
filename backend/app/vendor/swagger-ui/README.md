# Swagger UI (vendored)

Served at `/api/docs/static/` by `app/main.py` so the API docs work without internet access: FastAPI's default page
loads these files from cdn.jsdelivr.net.

- Package: `swagger-ui-dist@5.34.1` (Apache-2.0, see `LICENSE`, `NOTICE`, `swagger-ui-bundle.js.LICENSE.txt`)
- Tarball integrity: `sha512-VSr8fXfI93obYaQicLJbLUKGRxDojj/SfRJDDLCioGTUBj4BK/Nj4eE9jCeCAnJxVLi7iS+08PbiZLyrQKBkJQ==`
- Files are byte-identical to the tarball. The page links `swagger-ui-bundle.js`, `swagger-ui.css` and `favicon-32x32.png`;
  the license files ship alongside them as Apache-2.0 requires.

To update: `npm view swagger-ui-dist@<version> dist.tarball dist.integrity`, download the tarball, check its sha512
against `dist.integrity`, copy the same files over and update this note.
