# [GitHub Stats Visualization](https://github.com/4anti/Stats-Updater)

<p align="center">
  <img src="https://raw.githubusercontent.com/4anti/Stats-Updater/master/generated/overview.svg#gh-dark-mode-only" alt="Overview Stats" />
  <img src="https://raw.githubusercontent.com/4anti/Stats-Updater/master/generated/languages.svg#gh-dark-mode-only" alt="Language Stats" />
  <img src="https://raw.githubusercontent.com/4anti/Stats-Updater/master/generated/overview.svg#gh-light-mode-only" alt="Overview Stats" />
  <img src="https://raw.githubusercontent.com/4anti/Stats-Updater/master/generated/languages.svg#gh-light-mode-only" alt="Language Stats" />
</p>

Generate visualizations of GitHub user and repository statistics with GitHub
Actions. Visualizations can include data for both private repositories and
repositories you have contributed to, but do not own.

Generated images automatically switch between GitHub light theme and GitHub
dark theme.

## Background

When someone views a profile on GitHub, it is often because they are curious
about a user's open source projects and contributions. Unfortunately, public
stars, forks, and pinned repositories do not reflect contributions made to
private repositories, or total contributions beyond the current year.

This project collects profile and repository statistics via the GitHub GraphQL
and REST APIs on GitHub Actions (no external server required) and writes static
SVG cards into [`generated/`](generated).

## Privacy & API Notes

- Error and warning logs redact `owner/repo` paths so private repository names
  are not leaked in public GitHub Actions logs.
- GitHub lazily computes `/stats/contributors` (`202 Accepted`) and returns
  `204 No Content` for empty repositories. Traffic view counts cover the last 14
  days and require push access to the repository.

# Installation & Configuration

1. Create a personal access token (not the default `GITHUB_TOKEN`) with
   `read:user` and `repo` scopes.
2. Add a repository secret named `ACCESS_TOKEN` under
   [Settings -> Secrets and variables -> Actions](../../settings/secrets/actions).
3. Optional repository secrets / workflow environment variables:
   - `EXCLUDED`: comma-separated `owner/name` repositories to ignore (e.g. `4anti/Stats-Updater`).
   - `EXCLUDED_LANGS`: comma-separated languages to ignore (e.g. `html,tex`).
   - `EXCLUDE_FORKED_REPOS`: set to `true` to exclude contributed-to third-party repositories and count only owned non-fork repositories.
   - `TOP_LANGS`: maximum number of individual languages shown in `languages.svg` before folding the remainder into `Other` (default `12`; set `0` to show all).
   - `MIN_LANG_PERCENT`: minimum percentage share before folding a language into `Other` (default `0.05`; set `0` to disable).
   - `OWNER_AFFILIATIONS`: comma-separated GraphQL `ownerAffiliations` values (e.g. `OWNER` to exclude organization repositories).
   - `GITHUB_USERNAME`: optional override for the target username; defaults to the authenticated token owner (`viewer.login`).
4. Run the **Generate Stats Images** workflow manually from the Actions tab (or
   wait for the daily `00:05 UTC` schedule).
5. Embed the generated SVGs in your profile README:

```md
![](https://raw.githubusercontent.com/4anti/Stats-Updater/master/generated/overview.svg#gh-dark-mode-only)
![](https://raw.githubusercontent.com/4anti/Stats-Updater/master/generated/overview.svg#gh-light-mode-only)
![](https://raw.githubusercontent.com/4anti/Stats-Updater/master/generated/languages.svg#gh-dark-mode-only)
![](https://raw.githubusercontent.com/4anti/Stats-Updater/master/generated/languages.svg#gh-light-mode-only)
```

# Local Development & Testing

Requires Python 3.10+.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt -r requirements-dev.txt
.venv/bin/pytest -v
```

# Credits & Related Projects

- Originally based on [jstrieb/github-stats](https://github.com/jstrieb/github-stats)
- Inspired by [anuraghazra/github-readme-stats](https://github.com/anuraghazra/github-readme-stats)
- Uses [GitHub Octicons](https://primer.style/octicons/)
