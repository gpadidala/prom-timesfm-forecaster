## Summary

<!-- 1-3 bullets describing what changed and why -->

## Type of change

- [ ] Bug fix
- [ ] New feature
- [ ] Refactor (no behavioural change)
- [ ] Docs only
- [ ] Chart / deployment change
- [ ] Forecast metric schema change (requires ADR + version bump)

## Hard-rule checklist

- [ ] No new hardcoded values (config flows through `pydantic-settings`)
- [ ] Forecast metric names follow the §10 schema
- [ ] AKS uses AAD Workload Identity (never AAD Pod Identity)
- [ ] No secrets committed; ExternalSecret references where needed
- [ ] Coverage stays ≥ 80%
- [ ] `helm lint` passes for all three values files
- [ ] If touching `model.py`: TimesFM 2.5 API only

## Test plan

- [ ] `uv run pytest --cov-fail-under=80` is green locally
- [ ] `uv run ruff check . && uv run mypy src/` is clean
- [ ] If chart changed: `helm template` for AKS/GKE/EKS rendered cleanly
- [ ] If Dockerfile changed: image builds with `BAKE_MODEL=false`
