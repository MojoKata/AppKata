# Relay progress: CR1's unit U08, Trust signatures and keys

4 batches, from the schedule's U08 (15 findings: 2 High, 6 Med, 7 Low), from master at `9b6b3e8`.
One agent at a time; the coordinator checks each batch before the next starts, and pushes.

## Batch 1

Files touched: `src/appkata_core/gitsig.py`, `src/appkata_core/sync.py`, `src/appkata_core/transfer.py`,
`tests/test_trust.py`, `tests/skips/windows.txt`, `docs/requirements/R10-trust-and-the-appkata-md-file.md`,
`docs/requirements/R7-sources-perspective.md`.

Counts: fixed 3, no defect 0, remedy changed 0, set aside 0, still left 0, new 1.

| Finding | Outcome | Commit | Tests (all in `tests/test_trust.py`) | Shown failing |
|---|---|---|---|---|
| #227 | fixed | `b618269` | the seven under "changes that arrive through a merge": `test_an_unsigned_change_that_arrives_through_a_merge_is_refused_and_stays_refused` (2 cases), `test_a_signed_change_that_arrives_through_a_signed_merge_is_applied`, `test_a_signed_change_under_an_unsigned_merge_is_refused_with_the_warning`, `test_an_unsigned_merge_that_takes_the_file_back_is_refused`, `test_a_signed_branch_not_built_on_the_applied_change_does_not_replace_it`, `test_adding_a_trust_takes_the_merge_as_the_commit_that_last_changed_the_file` | `git archive a8f60ae` to the scratch folder with the new test file over it: 7 failed, 7 passed. With the fix and `advance`'s descendant rule taken out by hand, the "signed branch" test alone fails. |
| #255 | fixed (tests only) | `2ff92c5` | six `test_a_walk_...` tests, each `[ssh]` and `[gpg]`; `test_a_bad_ssh_signature_in_a_trusts_history_is_refused_with_its_reason`; the OpenPGP answers (`..._checked_only_against_the_keys_given`, `..._expired_openpgp_key_is_bad`, `..._revoked_openpgp_key_is_bad`, `..._subkey_is_its_main_keys`, `..._without_gpg_is_a_key_that_is_not_known`); `test_a_signature_of_no_known_format_is_bad`; `test_a_new_openpgp_signer_is_pending_until_trusted` (3 cases) | A test gap: they pass on the code as it is. Shown to bite by seven hand changes to `gitsig.py`, each failing one new test: `_check_gpg`'s E, X/Y, R and B answers, the pending signer kept in `known`, `%GP` dropped for `%GF` (the subkey). An eighth (the `disabled` branch) was already caught by an existing test. |
| #228 | fixed | `d74e07f` | `test_an_address_git_would_read_as_something_else_is_refused` (15 cases), `test_the_addresses_a_trust_may_have`, `test_a_clone_takes_its_repository_as_a_repository_whatever_it_starts_with`, `test_adding_a_trust_says_that_its_address_is_refused`, `test_an_import_says_that_a_trusts_address_is_refused`, `test_a_sync_of_a_trust_with_a_refused_address_shows_it_as_unreachable` | `git archive 2ff92c5` with the new test file over it: 20 failed, 36 passed. The clone test failed there because the marker file was made: the finding's run reproduced on Linux (git 2.52, a destination under `a:b`). |

**new**

1. `src/appkata_core/sync.py`, `preview_trust` (the `tempfile.mkdtemp(prefix="appkata-trust-")` line): the temporary folder
    is kept for `add_trust` to move, and is never removed when the preview ends in an error or the user never
    confirms. Case: Add trust with an unreachable URL leaves `/tmp/appkata-trust-*` behind each time. Not fixed:
    no finding of this batch covers it. Not checked against the open findings.

**needs your eye**

1. `b618269` (#227), new R10.7.3 "Merges": a commit changed `AppKata.md` when its file differs from the file of
    any of its parents; the commits of a merged branch are checked like those on the main line; a merge whose
    file isn't the same as each of its parents' must be signed by an Authority (a forge's merge button makes one
    that is treated as unsigned); a signed merge doesn't vouch for an unsigned commit below it; the version
    applied is always built on the one applied before it.
2. `b618269`, what a user sees: a Trust whose repository takes changes in with merge commits nobody of its
    Authorities signed now shows the "unsigned" warning and stops updating at that merge, where before it showed
    nothing. That includes a merge that brings no change to the file at all when the merged branch started
    before the file's latest change (the merge's file differs from that parent's). See doubt 1.
3. `b618269`, adding or importing a Trust (R10.7.1): "the commit that last changed the file" is now the last of
    the same list a sync walks, so after a merge that changed the file it is the merge that must be signed.
4. `d74e07f` (#228), R7.6.1: "The URL is an `https`, `http`, `ssh` or `git` URL, the short SSH form
    (`git@host:path`), or the path of a folder or file on this computer. Anything else is refused before git is
    run, whether it was typed or came from an imported file (R11.2)."
5. `d74e07f`, new messages: the Add trust dialog's error "That isn't a repository's address: a Trust is a folder
    or a file on this computer, or an https, http, ssh or git URL."; the same text among an import's problems
    and as an unreachable Trust's detail; and "there is no folder or file at that path" for a path that
    doesn't exist (a local Trust whose folder was deleted shows that at its next sync, where it showed git's
    own error).

**needs a run**

1. The Windows run of the unit tests, for `tests/test_trust.py` and the eleven lines added to
    `tests/skips/windows.txt`: `scripts/test-windows-vm.sh --tests`. The new tests that don't need gpg run
    there (real merges, a commit re-made under its signature, `locate` with Windows paths); none was run on
    Windows. #228's Windows side (the drive letter's colon) is still reasoned, as the record says.
2. Tier 1 (CI on the push) for `tests/test_trust.py`: the OpenPGP tests ran here with gpg 2.4.5 only. The
    expired-key test uses gpg's `--faked-system-time`, and the revoked-key one the `openpgp-revocs.d` file gpg
    writes with a new key: an older gpg in the tier 1 image may differ.

**guard**

1. `tests/skips/windows.txt` (a shared file: add it to U08's files): the new tests that need gpg.
2. `docs/requirements/R7-sources-perspective.md` (a shared file: add it to U08's files): R7.6.1's sentence.

**Doubts for the coordinator**

1. #227's rule is the stated remedy, and it is strict: any unsigned merge whose file differs from one parent's
    is refused, also one that only merges an older branch that never touched the file (a forge's "Merge pull
    request" of unrelated work, in a repository that holds `AppKata.md` beside other things). A narrower rule
    would be safe too: a merge needs no signature when its file is one parent's and no other parent brings a
    commit that changed the file which that parent doesn't already hold. It accepts more, in the most
    sensitive code, so it was not taken without the owner: a question for the owner, not a defect.
2. With two signed lines no signed merge has joined, which of the two is applied depends on git's
    topological order of them (it is stable for a given history, and never goes back from what was applied).
3. `locate` now refuses `nostr://` addresses too. R10.7 names Nostr signatures for ngit Trusts, but nothing in
    the Trust code checks one, so such a Trust could not be added before either. If ngit Trusts are meant to
    work through `git-remote-nostr`, the list of schemes is where they come back.
4. #228's added note stays open by choice: an imported Trust's URL is not normalized as a Source's is
    (`urls.parse` would refuse any repository that isn't host/owner/name). Trust URLs are still compared as
    written when "already added" is decided.
5. `last_commit_touching` now walks the whole history's trees (`rev-list` and `diff-tree`) where it ran
    `git log -1`. Not measured on a large repository.
6. A bad OpenPGP signature names no signer (gpg's BADSIG gives only the short key id): the test holds that
    as it is. A good signature that has itself expired (gpg's X) has no test.
7. The record for #255 lists `src/appkata_core/devtools.py`; it was not changed. The expired, revoked and subkey
    keys are made by the tests' own gpg calls, since batch 3 moves the signing helpers.
