# Releasing
Features merge to `main` freely; releases are cut from `main` when there's something worth shipping.

## Feature workflow

1. `git switch main; git pull`
2. `git switch -c feature/short-name`
3. Commit as you go
4. Push, open a PR with a clear title (it becomes the release note), merge on GitHub
5. Delete the branch

Don't touch the version in feature branches.

## Release workflow

1. `git switch main; git pull`
2. Confirm the tree is clean: `git status --short` should print nothing. (If it's not, the version bump
   below won't be the only thing in the release commit.)
3. Preview: `uv version --bump minor --dry-run`
4. Bump: `uv version --bump minor`
5. Capture the version once, then reuse it — don't call `uv version --short` again per command:
   ```sh
   VERSION=$(uv version --short)
   git add pyproject.toml uv.lock
   git commit -m "Release v$VERSION"
   git tag -a "v$VERSION" -m "v$VERSION"
   git push; git push --tags
   ```
6. GitHub → Releases → Draft new release → pick the tag → **Generate release notes** → Publish

`uv version --bump` updates both `pyproject.toml` and `uv.lock` — stage both explicitly rather than
`git commit -am`, so the release commit can't accidentally pick up unrelated dirty files.

## Which bump?

| Change | Bump | Example |
|---|---|---|
| Bug fixes only | `patch` | 0.3.1 → 0.3.2 |
| New features, or breaking changes (pre-1.0) | `minor` | 0.3.2 → 0.4.0 |
| Stable API commitment / breaking change post-1.0 | `major` | 0.9.0 → 1.0.0 |

## When to release

- When `main` has something you or someone else needs
- Before deploying anywhere
- Batching a few merges per release is fine

## Deploying a specific version

```powershell
git clone --branch v0.4.0 <repo-url>
```
