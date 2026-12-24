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

## Batch 3

Files touched: `src/appkata_core/sshsig.py`, `src/appkata_core/devtools.py` (moved to `tests/devtools.py`),
`scripts/demo_data.py`, `scripts/areas.py`, `tests/test_sshsig.py`, `tests/test_trust.py`,
`tests/test_install_review.py`, `tests/test_audit_log_explore.py`,
`docs/hardening/mutation/baseline-store.json`, `docs/hardening/mutation/survivors/store.json`.

Counts: fixed 3, no defect 0, remedy changed 0, set aside 0, still left 0, new 0.

| Finding | Outcome | Commit | Tests | Shown failing |
|---|---|---|---|---|
| #252 | fixed | `5b5d3c2` | `tests/test_sshsig.py`: `test_the_module_that_verifies_signs_nothing` (no function of `sshsig` takes a seed or a private key, or is named as a signer or a key maker; its docstring cites R10.7). The existing tests hold the move: every SSH commit of `tests/test_trust.py`, and `test_the_ed25519_signer_of_the_tests_...` (RFC 8032's vector), now through `devtools`. | `git archive d5a4903` to the scratch folder with the new test file over it: the new test failed, naming the four functions (and the signer's own test, which calls them at their new place). |
| #449 | fixed | `84414a9` | `tests/test_sshsig.py`: `test_no_release_carries_the_signing_helpers` (no `appkata_core.devtools`, and no module under `src/` is the helper, names it, or holds a signer or gpg's key maker). `tests/test_mutate.py`, `tests/test_areas.py`, `tests/test_imports_on_windows.py` and `tests/test_demo_remake.py` pass with the module at `tests/devtools.py`. | `git archive 5b5d3c2` with the new test file over it: the file can't be collected (`No module named 'devtools'`); with `tests/devtools.py` put there too, the new test alone fails (1 failed, 118 passed). |
| #840 | fixed | `0187442` | `tests/test_sshsig.py`: `test_a_key_written_another_way_is_no_other_key` (14 cases: five curve names, three RSA numbers, bytes after each kind's key), `test_bytes_after_a_signatures_last_field_are_refused` (12: the inner signature, the whole one, ECDSA's two numbers), `test_a_commit_whose_signers_key_is_written_another_way_is_bad_and_names_nobody`, `test_an_ed25519_point_has_one_form_where_its_x_is_zero`, `test_an_ecdsa_keys_coordinates_are_below_the_curves_prime`, `test_openssh_writes_a_key_the_one_way_that_is_taken`; the byte-change test no longer leaves the curve name out. `tests/test_trust.py`: `test_a_disabled_authoritys_commit_is_no_new_signers_with_its_key_written_another_way` (2). | `git archive 84414a9` with the two test files over it: 33 failed, 195 passed. The finding was read, not run: the `test_trust.py` test ran it end to end there (the Trust showed `unknown-signer`, not `bad`). |

**needs your eye**

1. `5b5d3c2` (#252): no requirement's text changes. `sshsig.py`'s docstring cites R10.7 and no longer names RHEL 8.
2. `84414a9` (#449): nothing a user sees. `scripts/demo_data.py` now adds `tests/` to its path (last on it) to
    import `devtools`; a checkout without `tests/` can't build demo data. The store area's mutation baseline was
    edited by hand (see guard 1 and doubt 2).
3. `0187442` (#840): no requirement's text changes: R10.8 already says a signature "that can't be read at all
    (cut short, or not what its format asks)" is not applied and names no new signer, and R10.7 that a key is an
    Authority's "by its fingerprint". What a user sees: a commit whose SSH signature has its key written any way
    but OpenSSH's, or bytes after a last field, shows "Commit abc1234: the signature can't be read; not applied."
    (problem `bad`) where it showed a new signer to approve; and such a signature names no claimed signer.
4. `0187442` also refuses three things the finding doesn't name, of its class (one key under two blobs), all in
    `sshsig.py`: an RSA key's numbers not written as an mpint is (zero bytes before, or the modulus without its
    zero byte); an ECDSA coordinate not below the curve's prime; an Ed25519 point with x zero and its sign bit
    set. OpenSSH writes none of them.

**needs a run**

1. Tier 1 (CI on the push): the whole suite with `devtools` at `tests/devtools.py`. Run here: `tests/test_sshsig.py`,
    `tests/test_trust.py`, `tests/test_install_review.py`, `tests/test_audit_log_explore.py`, `tests/test_mutate.py`,
    `tests/test_imports_on_windows.py`, `tests/test_demo_remake.py`, `tests/test_areas.py` and the document checks.
    The coverage job: the store area loses `devtools.py`, a file the tests ran nearly whole, so its figures
    (floor 76.3 lines, 65.2 branches in `tests/coverage-floor.json`) may fall under the floor; not measured here.
2. The demo data built from scratch, which no test here does (`build` signs every demo Trust through
    `devtools`): `scripts/demo_data.py build build/demo` (CI's tour job remakes it, since the script changed).
    Only its import and `devtools.ssh_key_line` were run by hand.
3. The Windows run of the unit tests: `scripts/test-windows-vm.sh --tests`. It unpacks every file git lists, so
    `tests/devtools.py` is there; none of the new tests skips anywhere.
4. #449's own proof, a search of the built packages (CI's AppImage and Windows build artifacts) for `devtools.py`
    and the signing functions: not done here (no build is run on this machine).

**guard**

1. `docs/hardening/mutation/baseline-store.json` and `docs/hardening/mutation/survivors/store.json` (no other unit
    claims them: add them to U08's files). `tests/test_mutate.py` holds every file a baseline names to exist, so
    the moved module's entry and its 41 survivors were taken out, and the area's totals lowered by the file's own
    counts (300 changes: 252 killed, 41 survived, 7 no tests). Written with `mutate.dump_survivors`, so the form
    is the script's.

**Doubts for the coordinator**

1. `tests/devtools.py` reaches into `sshsig`'s private names (`_enc`, `_mul`, `_B`, `_L`, `_string`) for the
    Ed25519 arithmetic, as the record says the signer would. A change to those in `sshsig.py` now breaks a file
    outside `src/`; RFC 8032's vector in `tests/test_sshsig.py` is what would show it.
2. The trust area's mutation record (`survivors/trust.json`) still lists 11 survivors in `sshsig.py` functions that
    no longer exist there (`ed25519_keypair`, `ed25519_sign`, `sign_ed25519`). The file exists, so the test passes,
    and `mutate.py stale` already calls the module changed (every batch changed it). Left for the area's next run.
    The store record's hand edit could instead be the area run again.
3. #840: `signer_blob` now raises for a key whose type isn't text, where it returned the blob (one existing test
    case changed to say so). `gitsig.check_commit` showed no signer for it before either (`key_line` raised).
4. #840: an ECDSA signature's own two numbers (r, s) are still read loosely (`mpint`), and a signature's point R in
    Ed25519 is not part of any fingerprint: a signature can still be written more than one way (ECDSA's s and
    n - s always could), which changes the commit's id and nothing else. Only the key decides who signed.
5. #840: Ed25519 keys of small order ((0, 1), (0, -1) and the six others) are still taken as keys, as OpenSSH
    takes them: a signature anyone can write verifies with them. It gives nothing a made-up key doesn't (the signer
    is unknown, and pending), unless a user approves such a key as an Authority. Not refused; the new test's
    comment says so. A new finding if the owner wants them refused.
6. #840: the alternative (fingerprint the parsed fields) was not taken: the fingerprint must stay the one
    `ssh-keygen -l` prints, and strict reading gives that.
7. `tests/test_sshsig.py` now takes about 6 s here (149 tests); `test_no_release_carries_the_signing_helpers` and
    `test_the_module_that_verifies_signs_nothing` sit in it because both are about the SSH signer, though #449's
    record names no test file.

## Batch 4

Files touched: `src/appkata_core/gitsig.py`, `src/appkata_core/sync.py`, `tests/test_trust.py`,
`tests/skips/windows.txt`, `docs/requirements/R10-trust-and-the-appkata-md-file.md`.

Counts: fixed 6 (one of them with a part of its remedy changed, #242), no defect 0, remedy changed 0, set aside 0,
still left 0, new 3.

| Finding | Outcome | Commit | Tests (all in `tests/test_trust.py`) | Shown failing |
|---|---|---|---|---|
| #241 | fixed (the owner's decision) | `5367ab4` | `test_an_expired_authoritys_key_is_read_again_from_the_keys_its_trust_publishes`, `..._is_asked_of_the_key_server_when_its_trust_publishes_no_newer_copy`, `..._with_no_newer_copy_anywhere_stops_the_change`, `test_a_key_that_is_not_the_authoritys_is_never_taken_for_it`, `test_a_revocation_the_trust_publishes_stops_the_keys_next_change_and_an_older_copy_does_not_undo_it`, `test_one_key_is_taken_out_of_its_copies_with_all_they_say_of_it_and_nothing_else` | `git archive 93fd12f` to the scratch folder with the new test file over it: 5 failed, 80 passed. The sixth (`..._is_not_the_authoritys_...`) passed there, as it should: it holds what must not get in. The finding was read, never run: the fixture makes a key in 2020 with a year to run (gpg's `--faked-system-time`), adds the Trust with a gpg whose clock is in 2020, and syncs today. |
| #242 | fixed; one part of the remedy not taken | `a54b0c2` | `test_a_trust_whose_commit_a_subkey_signed_is_added_under_the_main_key` (3 cases), `test_a_new_signer_who_signs_with_a_subkey_is_pending_under_the_main_key_and_trusted_by_it` (2) | `git archive 5367ab4` with the new test file: 2 failed, 88 passed (the two with the key in the repository; with the key on the key server it worked before, as the finding says). The finding's case 2, which rested on reading, ran there: the pending signer was under the subkey's fingerprint. |
| #625 | fixed | `5cd63fb` | `test_every_gpg_run_has_a_home_made_for_it_and_the_users_own_is_never_made` | `git archive a54b0c2` with the new test file: 1 failed, 90 passed, on `gpg --with-colons --import-options show-only --import` run with no `GNUPGHOME`. |
| #623 | fixed | `5bcebbc` | `test_a_signer_whose_key_is_one_of_several_in_a_file_is_named_by_it_and_only_it_is_kept` (2 cases) | `git archive 5cd63fb` with the new test file: 2 failed, 91 passed ("Alice First" for Bob's fingerprint, the finding's own run). |
| #262 | fixed (the owner's decision) | `0ae0de2` | `test_a_trust_publishes_its_keys_as_armored_asc_or_pub_files_under_appkata_keys` | `git archive 5bcebbc` with the new test file: 1 failed, 93 passed (the armored key in `d.gpg` was read). The document checks pass. |
| #288 | fixed | `35f6538` | `test_a_commit_whose_key_is_found_nowhere_offers_nobody_as_a_signer_and_is_looked_for_again`, `test_an_authoritys_key_found_for_a_commit_is_stored_and_the_change_applied` (2 cases), `test_a_new_signers_key_that_is_found_and_does_not_make_the_signature_good_offers_nobody`; two existing tests changed to the new answer (`test_a_walk_stops_at_a_signer_who_is_no_authority[gpg]`, `test_a_new_openpgp_signer_is_pending_until_trusted[nowhere]`) | `git archive 0ae0de2` with the new test file: 6 failed, 92 passed (the four new cases and the two changed ones). The finding was read, not run: the dead end ran there (an enabled Authority, the change never applied). |

**remedy changed** (a part of one, between two ways to the same behaviour)

1. #242: the remedy has `gpg_key_info` list subkey fingerprints. Not taken: the lookup no longer picks a key by any
    fingerprint. It tries each published file by itself (then the key server's answer), gpg says whether the file
    holds the key, and the check names the main key. Nothing would read a list of subkeys. `gpg_key_info` itself is
    gone since #623's commit (no caller left). The remedy's last sentence (no pending signer without a key, and the
    message) is #288's remedy too and is in #288's commit.

**new**

1. `src/appkata_core/gitsig.py`, `advance` (the `gpg_keys = [a.key for a in authorities ...]` line): a pending
    signer's stored key is imported beside the Authorities' keys for every check. A pending signer can make a key
    of their own that names an Authority's main key as its subkey (gpg's "existing key"; without the Authority's
    secret key it has no cross-signature). Case, reasoned and not run: with that key in the keyring, gpg may find
    the Authority's signature under the pending key's subkey and refuse it ("not cross-certified"), so the
    Authority's later commits show as bad until the pending signer is ignored. Nothing is accepted that shouldn't
    be, and whoever can push such a commit can stop a Trust with an unsigned one anyway. `gpg_key_of` is written
    against the same trick (`test_one_key_is_taken_out_...` builds such a key). A fix: check with the enabled
    Authorities' keys first, and with a pending key only for a commit no Authority's key verifies. Not checked
    against the open findings.
2. `docs/requirements/R13-audit.md`, the **Trusts** line: "refusing a change (unsigned, disabled authority, bad
    signature, rewritten history)" doesn't name a change whose key couldn't be found, which #288 now records as
    refused with the reason `no-key`. The file is other units' (U13, U26, U29), so it was not changed.
3. `docs/hardening/mutation/survivors/sources.json` (and the trust area's record): survivors are listed under
    `_lookup_gpg_key` and `gpg_key_info`, functions that are gone, and `sync_trust`'s and `preview_trust`'s lines
    have moved. Batch 3's doubt 2 is the same state for `sshsig.py`; left for the areas' next runs.

**needs your eye**

1. `5367ab4` (#241), new R10.7.4 "An OpenPGP key that changes": at every sync AppKata reads the keys the Trust
    publishes in `.appkata/keys/`, at the tip of its branch, and adds to its copy of an Authority's key what a
    published copy of the same key holds; a copy is of the same key by its main key's fingerprint; only what the
    key's owner signed is added and nothing is taken away (an older copy doesn't undo a revocation or an expiry
    date); keys.openpgp.org is asked only when an enabled Authority's key has expired and the repository had no
    newer copy; a change signed by an expired or revoked key counts as one whose signature doesn't verify.
2. `5367ab4`, what a user sees: a Trust whose Authority extended a key and published it goes on updating, where it
    stopped for good at "the signing key has expired"; a Trust that publishes a revocation stops at that key's next
    change with "the signing key was revoked". The keys are read at the tip, from commits nobody need have signed
    (see doubt 1).
3. `a54b0c2` (#242), R10.7.1: "An OpenPGP Authority is a main key, known by that key's fingerprint. A commit signed
    with one of the key's signing subkeys is signed by that Authority, and it is the main key's fingerprint and user
    ID that are shown, when a Trust is added and for a new signer (R10.8)."
4. `5bcebbc` (#623): no requirement's text changes in that commit (R10.7.1's "Of a file of several keys only the
    signer's key is kept" comes with #262's). What a user sees: Add trust names an OpenPGP signer by the user ID gpg
    reads from the key that verified, as a sync always did.
5. `0ae0de2` (#262), R10.7.1, the decision's text: the two places a key is looked for, in order; the layout of
    `.appkata/keys/` ("armored OpenPGP public keys ... in files named `*.asc` or `*.pub`, one key or several to a
    file, in the folder or a folder below it ... read as the commit being checked has it"); keys.openpgp.org and
    its request (`https://keys.openpgp.org/vks/v1/by-fingerprint/<fingerprint>`), "That fingerprint is all the
    request says: not the Trust, its URL or the commit. As with any request, the key server also learns the address
    it came from and when", and when it is asked (a Trust being added, each Sync while a change's key hasn't been
    found, and R10.7.4's case); that a found key proves nothing until the signature verifies and the user confirms.
    A file named `*.gpg` is no longer read.
6. `35f6538` (#288), R10.8: the new-signer item now says "with a signature that verifies", and a new item: "A change
    signed with an OpenPGP key that AppKata can't find (R10.7.1) is not applied either, and the Trust row's warning
    names the key and the commit. Nothing has verified the signature, so nobody is shown as a new signer, whatever
    author the commit names. The key is looked for again at each Sync. Once it is found, its owner is a pending
    new signer as above; when it turns out to be an Authority's own key, in a newer copy than AppKata had
    (R10.7.4), that copy is kept and the change is applied."
7. `35f6538`, what a user sees: a new problem on a Trust, `no-key`, with the row's text "The OpenPGP key
    <16 digits> that signed <commit> couldn't be found (looked in .appkata/keys/ and keys.openpgp.org); changes from
    it on aren't applied." (Add trust's own words), where a "New signer · not trusted" row with the commit author's
    name was shown. The Audit gets "refused a change to" with the reason `no-key`. A new signer whose key is found
    but revoked or expired is a bad signature with that reason, and no pending signer. An Authority who signs with a
    subkey added since, the newer key being on the key server alone, is followed without a question.

**needs a run**

1. Tier 1 (CI on the push) for `tests/test_trust.py`: the 19 new OpenPGP cases ran here with gpg 2.4.5 and git 2.52
    only. `test_one_key_is_taken_out_...` drives `gpg --expert --edit-key ... addkey` choice 13 ("Existing key")
    through `--command-fd`, with a frozen `--faked-system-time`: another gpg may number or ask that differently. The
    `expired` fixture uses `--faked-system-time` and `--quick-set-expire`.
2. Tier 1 for `tests/test_forges.py::test_cancel_stops_a_trusts_key_lookup_and_the_trust_keeps_what_the_last_sync_stored`,
    which stands in for `gitsig.advance` and `gitsig.repo_gpg_keys` and wasn't run here (the file is not one this
    batch touched). It was read against the new loop: the stand-ins are still what `sync_trust` calls, with the same
    arguments, and the key server is asked the same URL. And for the files that call `sync_all`.
3. The Windows run of the unit tests: `scripts/test-windows-vm.sh --tests`, for the fourteen lines added to
    `tests/skips/windows.txt` (every new test needs gpg on the PATH). On Windows the product's gpg is Git for
    Windows' own: `--no-autostart`, `import-minimal`, `export-minimal` and `--delete-keys` were not run with it.
4. The clock runs (`scripts/test-clock.sh`), if they move the system's date: the `expired` fixture needs today to
    be after 2021, as batch 1's expired-key test does.

**guard**

Nothing: the guard names only the files of `docs/relay-u08/`. `tests/skips/windows.txt` is in U08's files since
batch 1.

**Doubts for the coordinator**

1. #241 reads the published keys at the branch's tip, whoever committed them: the copy must arrive before the
    commit it is needed for is checked, and a key file's commit doesn't change `AppKata.md`, so nothing asks that
    it be signed. That is safe as far as gpg's import is: a later date, a subkey or a revocation is taken only with
    the main key's own signature on it. What somebody with push access can do with it is publish a revocation or a
    date the key's owner made somewhere else, nothing of their own.
2. #241, the decision's limit: a revocation that is only on the key server is never seen (the key server is asked
    about an Authority's key only once it has expired). A Trust that wants its followers to see one publishes it in
    `.appkata/keys/`.
3. #241 costs gpg runs at every sync of a Trust that has OpenPGP Authorities and publishes keys: each published
    file is read in a home of its own for each such Authority (about four gpg runs a file, and a merge). Not
    timed on a Trust with many keys; the whole of `tests/test_trust.py` went from 15 s to 24 s with 19 more
    OpenPGP cases. A sync of a Trust with only SSH Authorities runs none of it.
4. The stored OpenPGP key is now always gpg's minimal export of the one key (no third-party signatures). The key a
    pending or first Authority gets is the merge of every copy in the place it was found (all files of the
    repository at that commit, or the key server's answer), not just the file that matched.
5. #262's sort note wanted the key server asked once for an unknown key, not at every sync. #288's remedy says
    "try again next Sync", and that was taken, since nothing stores that a key was asked for and a key uploaded
    later would never be found. R10.7.1 says it is asked at each Sync while the key isn't found. The owner's to
    change: the fingerprint of a signer nobody approved goes to keys.openpgp.org on every Sync until the key turns up
    or the commit is replaced.
6. #288: the record's test of "a Trust already in the dead end" is the `no key at all` case (an enabled Authority
    whose row has no key is given the key that is found). No code is there for it alone: it is the same path as an
    Authority's newer key. A dead-end row stored under a *subkey's* fingerprint (#242's case 2, before this batch)
    is not freed; no such row exists outside a developer's own data.
7. #288: an Authority's newer key found for a commit is stored without asking, also when it came from the key
    server and brought a new signing subkey. gpg takes a subkey only with the main key's signature, so it is the
    Authority's own act; R10.8 says so. A pending signer's row gets the same merge.
8. `sync_trust` now walks again after each key it fetches (at most once for a stopped commit and kind of stop), so
    a Trust with several commits by several signers whose keys are fetched is walked several times in one sync.
9. A good signature that has itself expired (gpg's `X`) is still reported as an expired key (batch 1's doubt 6),
    so it now also asks the key server once a sync; the answer changes nothing.
10. `tests/test_trust.py` reads the requirements through `tests/reqdocs.py` for two sentences (R10.7.1's names,
    R10.8's "nobody is shown as a new signer"), as `tests/test_forges.py` does.
11. `docs/gpg.md` (lines 61 and 91) still describes the lookup rightly, in a sentence; it was not changed (not in
    the records' files).
