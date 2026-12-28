"""Regression tests for data-publication and classification workflow contracts."""
from pathlib import Path
import json
import os
import subprocess
import textwrap

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent


def _workflow(name: str) -> str:
    return (REPO_ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")


def test_added_dates_publish_independently_of_category_changes():
    release = _workflow("release.yml")

    assert "schedule:" in release
    assert 'cron: "47 14 * * *"' in release
    assert "python3 scripts/mine_added_dates.py" in release
    assert "overwrite_files: true" in release


def test_auto_merge_checks_null_as_a_boolean():
    classification = _workflow("classify-new-casks.yml")

    assert "--jq '.autoMergeRequest != null'" in classification
    assert "--jq '.autoMergeRequest')\" = \"null\"" not in classification


def test_pending_review_disarms_previously_enabled_auto_merge():
    classification = _workflow("classify-new-casks.yml")

    assert "review_required == 'true'" in classification
    assert "gh pr merge --disable-auto" in classification


def test_icon_publication_cuts_a_release_for_the_fresh_manifest():
    icons = _workflow("extract-icons.yml")

    assert "actions: write" in icons
    assert "gh workflow run release.yml" in icons


def test_back_merge_targets_develop_with_a_merge_commit():
    sync = _workflow("sync-develop.yml")

    assert "--base develop" in sync
    assert "--head master" in sync
    assert "gh pr merge --auto --merge" in sync
    assert "--squash" not in sync
    # PAT author: bot-authored PRs stall on manual workflow approval
    assert "secrets.CLASSIFY_BOT_TOKEN" in sync


def test_pr_hygiene_can_assign_pull_requests():
    hygiene = _workflow("pr-hygiene.yml")

    assert "pull-requests: write" in hygiene
    assert "issues: write" not in hygiene


def test_identity_release_merges_seed_and_publishes_manifest():
    release = _workflow("release.yml")
    assert "scripts/app_identities.py --extracted /tmp/app_identities.json --seed app_identities.json" in release
    assert "git fetch --depth=1 origin icons" in release
    assert "            app_identities.json" in release
    assert "data/app_identity_variants.json" in release
    assert "data/package_product_reviews.json" in release
    assert "--identity-backfill" in _workflow("extract-icons.yml")


def test_release_stamps_curated_cli_tokens():
    release = _workflow("release.yml")
    assert "      - data/cli_tokens.json" in release
    assert "--slurpfile cli data/cli_tokens.json" in release
    assert "cliTokens: $cli[0]" in release

    tokens = json.loads((REPO_ROOT / "data" / "cli_tokens.json").read_text(encoding="utf-8"))
    assert tokens == sorted(set(tokens))
    assert all(isinstance(token, str) and token for token in tokens)


def test_release_stamps_house_pick_only_when_it_names_a_token():
    release = _workflow("release.yml")
    assert "      - data/house_pick.json" in release
    assert "--slurpfile pick data/house_pick.json" in release
    assert '(if ($pick[0].token | type) == "string" then {housePick: $pick[0]} else {} end)' in release


def test_house_pick_dispatch_keeps_inputs_out_of_shell():
    workflow = _workflow("set-house-pick.yml")
    input_lines = [line for line in workflow.splitlines() if "inputs." in line]
    assert input_lines == ["          TOKEN: ${{ inputs.token }}", "          NOTE: ${{ inputs.note }}"]
    assert 'python3 scripts/set_house_pick.py --token "$TOKEN" --note "$NOTE"' in workflow
    assert "--jq '.autoMergeRequest != null'" in workflow


def test_install_harvest_isolates_vendor_code_from_the_icons_writer():
    workflow = _workflow("harvest-installed-icons.yml")
    harvest = workflow.split("  harvest:\n", 1)[1].split("  publish:\n", 1)[0]
    publish = workflow.split("  publish:\n", 1)[1]

    assert workflow.count("contents: write") == 1 and "contents: write" in publish
    assert "persist-credentials: false" in harvest and "secrets." not in workflow
    assert "group: extract-icons" in publish
    assert 'TOKENS: ${{ inputs.tokens }}' in publish
    assert "run: gh workflow run release.yml" in publish


@pytest.mark.parametrize("cron,backfill,tokens,retry,expected", [
    ("43 15 * * *", "", "", "", "--limit 300"),
    ("7 3 1 * *", "", "", "", "--retry-parked"),
    ("17 5 * * 1", "", "", "", "--identity-refresh --limit 50"),
    ("", "true", "", "", "--identity-backfill --limit 300"),
    ("", "true", "vlc asana", "", "--tokens vlc asana"),
    ("", "true", "vlc", "true", "--retry-parked"),
])
def test_icon_workflow_routes_scheduled_and_manual_extraction(cron, backfill, tokens, retry, expected):
    workflow = _workflow("extract-icons.yml")
    assert "23 22 * * *" not in workflow  # bulk identity backfills are manually requested
    script = textwrap.dedent(workflow.split("        run: |\n", 1)[1].split("\n      # Keep", 1)[0])
    result = subprocess.run(
        ["bash", "-c", 'python3() { printf "%s\\n" "$*"; };\n' + script],
        env={**os.environ, "CRON": cron, "IDENTITY_BACKFILL": backfill,
             "TOKENS": tokens, "RETRY_PARKED": retry, "LIMIT": "300", "WORKERS": "1" if cron else "4"},
        capture_output=True, text=True, check=True,
    )
    workers = "1" if cron else "4"
    assert result.stdout.strip() == f"scripts/extract_icons.py --publish --workers {workers} {expected}"
    if cron:
        assert f'cron: "{cron}"' in workflow


def test_release_publishes_tap_categories_with_tap_icon_manifest():
    release = _workflow("release.yml")
    assert "      - data/tap_categories.json" in release
    assert "            tap-categories.json" in release
    assert "git show FETCH_HEAD:icons.json > /tmp/icons.json) || echo null > /tmp/icons.json" in release
    assert "{iconCasks: ($icons[0].taps // {} | keys)}" in release
    assert "data/tap_categories.json > tap-categories.json" in release


def _tests_step(anchor: str) -> str:
    """The shell script of the tests.yml step that starts at `anchor`."""
    step = _workflow("tests.yml").split(anchor, 1)[1].split("        run: |\n", 1)[1]
    lines = []
    for line in step.splitlines():
        if line and not line.startswith(" " * 10):
            break
        lines.append(line)
    return textwrap.dedent("\n".join(lines))


@pytest.mark.parametrize("pull_request,files,expected", [
    ("7", "README.md\nscripts/extract_icons.py", "true"),
    ("7", "scripts/unpack.py\nscripts/icons_state.py", "true"),  # a rename lists the old path too
    ("7", ".github/workflows/tests.yml", "true"),
    ("7", "categories.json\ndata/classification_report.md", "false"),
    ("7", "scripts/extract_icons_py\ndocs/scripts/extract_icons.py", "false"),
    ("", "scripts/extract_icons.py", "false"),  # a push: the pull request already ran them
])
def test_macos_tests_run_only_for_pull_requests_that_touch_extraction(tmp_path, pull_request, files, expected):
    output = tmp_path / "output"
    subprocess.run(["bash", "-ec", 'gh() { printf "%s\\n" "$FILES"; };\n' + _tests_step("- id: filter")],
                   env={**os.environ, "PR": pull_request, "FILES": files, "GITHUB_REPOSITORY": "o/r",
                        "GITHUB_OUTPUT": str(output)}, check=True)
    assert output.read_text(encoding="utf-8") == f"extraction={expected}\n"
    assert ".previous_filename // empty" in _workflow("tests.yml")


def test_an_unreadable_file_list_fails_instead_of_skipping_the_macos_tests(tmp_path):
    result = subprocess.run(["bash", "-ec", "gh() { return 1; };\n" + _tests_step("- id: filter")],
                            env={**os.environ, "PR": "7", "GITHUB_REPOSITORY": "o/r",
                                 "GITHUB_OUTPUT": str(tmp_path / "output")}, check=False)
    assert result.returncode != 0


@pytest.mark.parametrize("changes,extraction,passes", [
    ("success", "success", True), ("success", "skipped", True),
    ("success", "failure", False), ("success", "cancelled", False),
    ("success", "abandoned", False),  # undocumented: what GitHub reports when no Mac was free
    ("failure", "skipped", False), ("cancelled", "skipped", False),
])
def test_required_check_fails_unless_the_macos_tests_passed_or_did_not_apply(changes, extraction, passes):
    result = subprocess.run(["bash", "-ec", _tests_step("- name: Require the extraction tests")],
                            env={**os.environ, "CHANGES": changes, "EXTRACTION": extraction}, check=False)
    assert (result.returncode == 0) == passes


def test_required_check_runs_on_ubuntu_even_when_the_macos_job_is_dropped():
    required = _workflow("tests.yml").split("\n  test:\n", 1)[1]
    assert "needs: [changes, extraction]" in required
    # Without always(), a dropped macOS job skips this one, and a skipped check does not block merging.
    assert "    if: always()\n" in required
    assert "runs-on: ubuntu-latest" in required
    assert "CHANGES: ${{ needs.changes.result }}" in required
    assert "EXTRACTION: ${{ needs.extraction.result }}" in required
