# messageformat

[messageformat](https://github.com/messageformat/messageformat) 4.1.0 (built on 2026-12-23), the reference implementation of Unicode MessageFormat 2 in JavaScript, Apache License 2.0 ([`LICENSE`](LICENSE)): the renderer's catalog module formats its texts with it (`src/catalog.js`), as ai-platform's [ADR-0007](https://github.com/trungnguyen278/ai-platform/blob/main/docs/decisions/0007-catalogs.md) chooses for the robot's renderer.

- **Source:** the npm package `messageformat@4.1.0` (`mf2/messageformat` of that repository), which has no dependencies. SHA-256 of its tarball, `messageformat-4.1.0.tgz`: `3320a53d1230db813a5e4f192a2d257361fe2d8ddd218f210e88f6da5828e9ed`; its npm integrity: `sha512-ZLId0BYfsNhC6/MRwVFw1yTLgG9cbJwfTsjYSS2C59PdfJWVRsX7hthADvsXefBtTg2FKso0VAJmMJJOtnJ75w==`.
- **Built** into one file with esbuild 0.28.2, from an entry that takes what the renderer uses: the formatter, the parser and its walker, which the tests' checks of the catalogs use, and `DraftFunctions`, which hold `:date` and `:time`:
  ```sh
  npm install --ignore-scripts messageformat@4.1.0 esbuild@0.28.2
  cat > entry.js <<'EOF'
  export { MessageFormat, parseMessage, visit } from 'messageformat';
  export { DraftFunctions } from 'messageformat/functions';
  EOF
  npx esbuild entry.js --bundle --format=iife --global-name=messageformat --target=es2022 --outfile=messageformat.js
  ```
- **Two changes:** a header, which names the library, its licence and these changes, and a last line, `export default messageformat;`, which makes the bundle an ES module, as the renderer's modules are, in the forms that `tools/single_file.py` takes.

To update it, build a newer version the same way, check that it still passes the working group's tests (the renderer's tests run them), then update this file and the version that ai-platform's [`catalogs/README.md`](https://github.com/trungnguyen278/ai-platform/blob/main/catalogs/README.md) names for the robot's renderer, if it names one.
