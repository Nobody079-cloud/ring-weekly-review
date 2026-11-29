# Ring Weekly Review

A personal macOS tool that calculates weekly summaries of Oura overnight HRV, Readiness, daytime high stress, and daytime recovery. It creates a Markdown note for the account owner to read in Obsidian.

## Setup

- Install Python 3.12 or newer. The script uses the Python standard library.
- Install [ouracli 0.4.5](https://github.com/ouracli/oura/releases/tag/v0.4.5) and put its `oura` executable on your `PATH`. The upstream [Homebrew instructions](https://github.com/ouracli/oura#install) install the version currently offered by its tap. Check for `0.4.5` and commit `92981e0` with `oura --version`.
- Use your existing ouracli OAuth login with the `daily` and `stress` permissions. For initial setup, follow the [upstream OAuth instructions](https://github.com/ouracli/oura#connecting-your-real-ring) and run `oura auth login --scopes daily,stress` yourself. If you already use an authorized login, run the script directly.

## Run locally

From this checkout, point the script to a folder in your private, local-only Obsidian vault. Replace the example path with your own and use a separate folder from any Health Bridge notes.

```sh
python3.12 ring_weekly_review.py --output-dir "$HOME/Private Vault/Ring Weekly"
```

The script creates `YYYY-MM-DD.md` in that folder, using the most recent completed Saturday in `Asia/Hong_Kong` as the date. A run at 20:30 Hong Kong time each Sunday compares the seven days ending the previous day with the seven days before them. Sync Oura before running. If you schedule this command yourself, run it as your logged-in macOS user with access to your own Keychain, set the schedule to Sunday at 20:30 Hong Kong time, and give the scheduler the full interpreter and script paths and a `PATH` that includes `oura`.

For a past week, supply its Saturday explicitly.

```sh
python3.12 ring_weekly_review.py --output-dir "$HOME/Private Vault/Ring Weekly" --week-ending 2026-01-03
```

The note has a Notes section for manual edits. An existing file is kept, and rerunning for that date exits successfully without calling Oura. To regenerate a note, first move the existing file to a private location yourself. Query, decoding, and incomplete-pagination errors exit with an error and leave existing notes intact. The destination must support hard links, as macOS APFS does. A private temporary file beside the note lets the script publish complete content without replacing an existing path.

## How the numbers are calculated

The report groups Oura API v2 records by their `day` field. For each day, overnight HRV uses the longest `long_sleep` period. Equal durations use the latest sleep end time, and exact ties use the larger available HRV. Stress and recovery values are converted from seconds to minutes. The table shows the average over days that have a value, the number of those days out of seven, and the difference when both weekly averages are available. A measured zero counts toward coverage. A null or absent value is missing.

## Data and privacy

The account owner's local `oura` CLI makes the authorized requests to Oura. The script handles responses in memory and writes only the weekly summary to the chosen local folder. It does not read OAuth credentials directly, call an LLM, or upload or print raw data. Keep API responses and derived notes out of Git, cloud-sync folders, shared vaults, and AI tools. Retain local summaries only as long as needed for their authorized purpose. Before running with real data, review the [Oura API and MCP Agreement](https://cloud.ouraring.com/legal/api-agreement), including its limits on aggregation and storage. See the [privacy policy](PRIVACY.md) and [terms of service](TERMS.md).

Health Bridge and its weekly-review workflow run independently. Their notes and these notes can be read separately in Obsidian.

## Tests

```sh
python3.12 -B -m unittest -v
```

Tests use synthetic data and require no Oura login.
