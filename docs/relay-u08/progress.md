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

## Batch 2

Files touched: `src/appkata_core/sshsig.py`, `src/appkata_core/gitsig.py`, `src/appkata_core/sync.py`,
`tests/test_trust.py`, `tests/test_sshsig.py` (new), `scripts/areas.py`,
`docs/requirements/R10-trust-and-the-appkata-md-file.md`.

Counts: fixed 4 (one of them tests only), no defect 0, remedy changed 0, set aside 0, still left 0, new 2.

| Finding | Outcome | Commit | Tests | Shown failing |
|---|---|---|---|---|
| #229 | fixed | `e994e39` | `tests/test_trust.py`: `test_an_ssh_signature_that_cannot_be_read_is_a_bad_signature` (11 cases: `check_commit`, `advance`, a Trust's sync and Add trust's preview for each), `test_a_verifier_that_fails_on_a_signature_makes_it_a_bad_one` (3 kinds of error), `test_a_trust_whose_sync_fails_unexpectedly_shows_it_and_the_trusts_after_it_are_synced`, `test_a_sync_goes_on_past_a_trust_whose_failure_could_not_be_written` | `git archive 6599d8e` to the scratch folder with the new test file over it: 11 failed, 61 passed. The six unreadable signatures that failed are the two of the finding (base64 of 1 and 5 characters, a namespace that isn't text) and their siblings (hash name, signature type, key type); the five that passed were already an `SshSigError`. |
| #230 | fixed | `48efe05` | `tests/test_sshsig.py`: `test_an_rsa_key_larger_than_openssh_takes_is_refused_before_it_is_used` (4 sizes), `..._smaller_than_2048_bits_is_refused` (3), `test_an_rsa_exponent_longer_than_32_bits_is_refused_before_it_is_used` (3), `test_an_rsa_exponent_of_one_is_refused`, `test_an_rsa_exponent_no_key_has_is_refused` (4), `test_the_findings_own_signature_is_refused_at_once`, `test_an_rsa_signature_is_one_number_in_one_form`; still verifying: `test_an_rsa_key_of_a_size_openssh_takes_is_verified` (3), `test_an_rsa_exponent_keys_have_is_verified` (8) and OpenSSH's own RSA signatures (2048, 3072, 4096). `tests/test_trust.py`: `test_a_commit_signed_with_an_rsa_key_too_large_to_check_is_refused_with_its_reason` | `git archive e994e39` with the two test files over it: `tests/test_sshsig.py` 17 failed, 14 passed; `tests/test_trust.py` 1 failed, 72 passed. The oversized keys and the long exponents are signatures that *verified* before (made-up keys built around the signature), so the tests need no timing; the finding's own input is held by a `pow` that fails the test if it is reached. |
| #254 | fixed (tests only) | `e09a49a` | `tests/test_sshsig.py`, 117 tests in all: OpenSSH's signatures as constants (Ed25519, RSA 2048/3072/4096, ECDSA P-256, each hash; P-384, P-521; namespace "file"; a commit git signed with `gpg.format=ssh`), each refusal, 15 malformed armors, every truncation and every one-byte change of a signature, the forms of each kind's signature, the tests' own Ed25519 signer against RFC 8032 | A test gap: they pass on the code as it is. Shown to bite by 25 hand changes to `sshsig.py`, one at a time, each failing the file: `verify` without its `ok` check, each of the three verifiers answering yes, and each single check taken out (namespace checked, namespace signed, hash name, the three key-and-signature pairings, Ed25519's s bound and length, P-256's r and s bounds, its point-on-curve check, its r comparison, RSA's hash choice, padding, size and exponent bounds and s below n, strict base64, names as text, the version, the truncation check, the fingerprint's form). |
| #169 | fixed (text) | `38e9827` | `tests/test_trust.py`: `test_a_signature_by_an_ssh_key_of_a_type_that_is_not_checked_is_not_applied_and_names_no_signer` (4 key types) holds the new sentence | The fault was R10.7's text; the code already did what it now says, so the test passes before the commit. The document checks pass (`test_doccheck`, `test_doc_links`, `test_docs_facts`, `test_public_text`). |

**new**

1. `src/appkata_core/sshsig.py`, `verify` (the `k.string()   # curve name` line): the curve name inside an ECDSA key blob is
    read and not compared with `nistp256`. Case: a P-256 signature whose key blob says `nistpXYZ` verifies, as a
    key with another fingerprint (run: it did). The key is the same one, so nothing is accepted that shouldn't be:
    such a commit is by no Authority. `test_a_signature_with_any_one_byte_changed_is_refused_as_one` leaves those
    eight bytes out, with a comment; the fix lets them back in.
2. `src/appkata_core/sshsig.py`, `verify` and `signer_blob`: bytes after the last field are never refused, in the key
    blob (an Ed25519 key with `junk` after its 32 bytes), in the inner signature and after the whole signature
    (run: all three verify). The first gives one key any number of fingerprints. Case: a disabled or removed
    Authority's own signed commit, its key blob re-wrapped with bytes added, is no longer "signed by a disabled
    authority" but a pending new signer under the same name (R10.8); the user would have to choose Trust signer.
    Both are one class (a signature verifies with bytes in it that nothing checks) and one small fix in
    `verify`: compare the curve name, and refuse what is left in each reader. Not fixed: found while writing
    #254's tests, which change no source file. Not checked against the open findings.

**needs your eye**

1. `e994e39` (#229), R10.8, two new items: "A change whose signature doesn't verify is not applied either, with the
    same warning: one that doesn't match the commit, and one that can't be read at all (cut short, or not what its
    format asks). Such a signature names no new signer." and "A Trust that can't be synced, for one of these
    reasons or any other, says so on its row and doesn't hold back the Sync of the other Trusts or of the apps."
2. `e994e39`, what a user sees: a commit with an unreadable SSH signature shows on the Trust's row as
    "Commit abc1234: the signature can't be read; not applied." (problem `bad`), and Add trust answers "The
    signature on abc1234 couldn't be verified: the signature can't be read." A Trust whose sync ends in an error
    nobody expected shows "This Trust couldn't be synced: <the error, on one line>" (problem `unreachable`, the
    record's choice of the two), keeps what it had applied, and clears at the next sync that works.
3. `48efe05` (#230), R10.7: "An RSA key is one of 2048 to 16384 bits, the largest OpenSSH takes, with a public
    exponent of at most 32 bits" (#169's commit then moved the sentence into its paragraph on key types). The
    record said to leave R10.7 as it is, since no requirement named a key size; the brief asks that a rule on which
    commits a sync accepts be in its requirement, so it is there. See doubt 1.
4. `48efe05`, messages: "an RSA key of N bits isn't accepted (2048 to 16384 bits are)" and "the RSA key's exponent
    isn't accepted", as a bad signature's reason on the Trust's row and in Add trust. A key under 2048 bits said
    "the signature doesn't match" before.
5. `38e9827` (#169), R10.7: the SSH item is "verified by AppKata itself against the Authorities' public keys. An SSH
    signature carries the key it was made with: the commit is accepted when the signature verifies with that key
    and the key is an enabled Authority's, by its fingerprint. No `allowed_signers` file is built and OpenSSH isn't
    used, because ..."; and a new paragraph: "The SSH key types that are checked are Ed25519, RSA and ECDSA P-256.
    ... A signature made with any other SSH key (ECDSA P-384 or P-521, a hardware-backed `sk-` key, DSA, an RSA key
    outside those sizes) can't be verified: the change counts as one whose signature doesn't verify (R10.8) and is
    not applied, and such a key can't become an Authority."

**needs a run**

1. The Windows run of the unit tests, for `tests/test_sshsig.py` and the new tests of `tests/test_trust.py`:
    `scripts/test-windows-vm.sh --tests`. None of them skips anywhere (no gpg, no OpenSSH: the signatures are
    constants), so no line was added to `tests/skips/windows.txt` or `tests/skips/tier1.txt`. One test writes a
    fixed commit object with `git hash-object` and holds its id.
2. Tier 1 (CI on the push) for the two files, and for the files that call `sync_all` and weren't run here
    (`tests/test_forges.py`, `tests/test_backend.py`): `sync.py` gained two `except Exception` branches.

**guard**

Nothing: the guard names only the files of `docs/relay-u08/`. `tests/test_sshsig.py` and `scripts/areas.py` are in
U08's files.

**Doubts for the coordinator**

1. #230's exponent bound is 32 bits (the finding's own figure). Real keys use 65537; some very old ones 35 or 37.
    A key with a longer exponent, which OpenSSH itself would take up to OpenSSL's limits, is now refused: a
    Trust signed with one could not be added. None is known to exist.
2. #230's second half (compare the fingerprint with the Authorities before verifying) was not taken, as the
    record allows: the worst key still accepted costs 0.02 s here, and an unknown signer's signature has to be
    verified anyway. `gitsig.py` is unchanged by that commit, though the record lists it.
3. #229's net in `sync_trust` is wider than the remedy's "in `sync_all`": it also holds the thread behind Trust
    signer (`backend.trustSigner`), and `sync_all` has a second one that only logs, for a failure that could not
    be written to the Trust's row. An error in the code now shows on a Trust's row as "couldn't be synced" and in
    the log with its traceback, where it ended the Sync with "Sync failed". `backend.previewTrust`'s bare thread
    is as it was (the record: not in the remedy); `preview_trust` still passes on an error that isn't git's.
4. `check_commit` now takes any `ValueError` or `struct.error` from the verifier as a bad signature. That is
    fail-closed (nothing is applied), and it would also hide a fault of the verifier's own behind "the signature
    can't be read"; `tests/test_sshsig.py` is what would show one.
5. The RSA-size and RSA-exponent tests went to `tests/test_sshsig.py`, not `tests/test_trust.py` as #230's proof
    says (its note allows it), so that file and its line in `scripts/areas.py` first appear in #230's commit and
    #254's adds to it.
6. The test keys were made in the scratch folder and are gone with it: the constants can't be made again
    byte for byte, only replaced. No private key is in the repository. The fixed commit object names a tree
    that the test's repository doesn't hold; `check_commit` doesn't need it.
7. `test_a_signature_with_any_one_byte_changed_is_refused_as_one[ECDSA P-256]` takes about 3.3 s here (the P-256
    check is 50 ms in pure Python, and each changed byte of r, s or the message's fields reaches it); the whole
    file about 5.5 s.
8. `blob_from_line` in `sshsig.py` has no caller in `src/` (a test now holds what it returns). Left as it is.
