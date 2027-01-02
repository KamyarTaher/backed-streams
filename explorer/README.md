# Backed Streams explorer

This offline explorer follows a hosted service through qualification for a separate Filecoin f02 reward stream. It also compares residual burn, operator cash flows, blind-pilot decisions and local conformance results.

On opening or reset, Q5 with all gates passing shows the two-quarter trial alongside the four-quarter proposal. The chart follows the selected duration. Both totals use the same launch, gate path and seven-day promotion hold.

## Open locally

Open `index.html` directly in a browser. All calculations and downloads run on the device. The site uses plain JavaScript, system fonts and inline SVG. It has no external dependencies, analytics, service worker or API calls.

For a local HTTP preview, run the following command from `explorer/` and open [127.0.0.1:8000](http://127.0.0.1:8000/).

```sh
python3 -m http.server 8000 --bind 127.0.0.1
```

Use the navigation or link directly to `#lifetime`, `#headroom`, `#economics`, `#pilot` or `#verification`. Hover over a period or focus it with the keyboard to read the amount. The expandable period table preserves all FIL decimal places. The top download button saves the complete bundle. Under Verification, open the source list to download individual CSV files.

## Publish on GitHub Pages

Only the following five files are needed for the public site. Keep them together with their original names.

```text
index.html
styles.css
app.js
data.js
data.json
```

For a dedicated Pages repository, place these files in the root of the publishing branch. For an existing repository with no Pages site, place them in its top-level `docs/` directory. Keep private reports and other mission files outside the publishing directory.

1. Commit and push the five files when ready to publish.
2. In the repository, open **Settings → Pages → Build and deployment**.
3. Under **Source**, select **Deploy from a branch**. Select the publishing branch and either **/ (root)** or **/docs**, matching the directory above. Select **Save**.
4. After the Pages deployment finishes, open **Visit site** in Pages settings. Check the Q5 example, the Q6 miss control and the data download. Relative paths also work under a project URL such as `https://OWNER.github.io/REPOSITORY/`.

An existing Pages site can serve the five files together in an `explorer/` subdirectory of its published tree. Use the site's URL followed by `explorer/`. No build command or credentials are needed by the page.

## Rebuild and verify

Use Python 3.9 or newer and Node.js 18 or newer. The generator uses the Python standard library. From `explorer/` run

```sh
python3 -B build_data.py
python3 -B build_data.py --check
python3 -B test_explorer.py
```

The last command runs the JavaScript calculations through Node and checks them against Python, including all launch paths, every integer residual share, the full upheld-count range, every APR and both price paths for every setting. The absolute tolerance is below `1e-6`. USD values are compared at full precision against independent calculations and at cents against the published cash-flow rows. The checks also validate source hashes, CSV round trips, JavaScript syntax and page copy.

The browser check uses the locally installed Node package `playwright` with its bundled Chromium and an isolated temporary profile. It runs offline and checks both color modes, narrow and wide screens, controls, downloads, console errors and network attempts. It skips when Playwright or its Chromium executable is absent. To require the browser check, use

```sh
REQUIRE_BROWSER=1 python3 -B test_explorer.py
```

### Inputs and provenance

The generator reads these inputs relative to `explorer/`. It writes only `data.json` and `data.js`. The `--check` option rebuilds in memory and fails on any difference.

| Input | Use |
| --- | --- |
| `../sim/results/*.csv`, `../sim/results/*.json` | All result tables, parameters, actor records and trace data |
| `../sim/results/RESULTS.md` | Sampling window and cadence |
| `local-verification.txt` | Local Python, reproduction, Solstice, storage, size and Halmos run excerpts |
| `registry-foundry.txt` | Separate Forge build, runtime sizes, unit and fuzz tests, and grouped invariants |
| `../sim/proofs/RESULTS.md` | Theorem totals, proof subjects, replayed mutations and finding states |
| `../sim/solidity/EnvelopeVectors.sol` | Number and sequence of generated envelope vectors |
| `../sim/calibration/`, code, tests and pinned dependencies | Source and cross-platform data/report digests for the verified run (the five PNG charts are validated for PNG header and positive dimensions rather than cross-platform byte equality) |

The bundle stores SHA-256 digests of the original bytes under `sources`. CSV cells remain strings, including empty cells and trailing zeros. JSON integers outside JavaScript's exact integer range become decimal strings. The JavaScript bundle contains the exact UTF-8 JSON text for offline use. Only the simulation tables, digests and extracted facts enter the bundle.

The builder checks each proof subject against its report fingerprint. It also compares the aggregate digest of the inputs and generated results with the local run record. To reproduce that digest after rerunning the suites, use `python3 -B -c 'import build_data as b; print(b.input_digest())'`. The digest covers the sorted lines `<sha256>  <relative path>` with an LF after each line. Keep the two local run records with the exact sources they describe. Refresh them from successful runs before building against changed inputs. Rebuilding the explorer does not execute the underlying suites.

The 128,000 calls belong to Solstice's upstream SRA campaign. The independent registry run checks ten properties together over 32,768 calls. The proof suite covers the Python registry and selected Solidity library properties. Mock behavior and storage-layout agreement do not establish deployed behavior.

## Interpret the controls

- **Funding horizon.** The launch selector names the check. Capacity begins after the modeled registration hold. The chart separates qualification, the second hold and the pool available after promotion. The smaller position is one possible share before recipient limits. The wind-down and selection examples remain fixed when the launch changes. The single hosted Python refund is 60,000 FIL. The two hosted Solidity vaults return 30,000 FIL in a separate zero-capacity test.
- **Headroom.** The issuance chart averages the all-pass rows of `room.csv` over the report's measured window. The FIL breakdown scales the Backed Streams row of `attacks.csv` by the selected share divided by the reference share. The implied full residual is the reference budget divided by its allocation fraction. Unused pool and the unoffered residual burn. This illustration holds the recipient mix fixed. It cannot predict changing demand or new grants at different caps. The market medians are a separate simulation.
- **Operator economics.** The capital-cost model discounts the registry cash flows at nominal APR divided by quarters per year. The price model fixes the grant in FIL, converts the upfront share at the setting price and values the remainder at release. The lower-price drop combinations are calculated sensitivities. Principal is valued separately. The Q1 fee benchmark is hypothetical.
- **Blind pilot.** The interval inverts equal-tailed binomial probabilities, including the two boundary counts. The cases illustrate power under independence. Clearing the lower-bound test alone still leaves a recommendation to abstain pending evidence on both cohorts, wrongful decisions, timing and costs.
- **Verification.** The wire inspector separates observed actor integers from modeled records. The larger envelope-vector check concerns fixture regeneration. The pinned Rust blobs lack a parent commit and network bundle manifest.
