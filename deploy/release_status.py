"""Read-only beta and production status from Gitea, the canonical CI and deploy host.

Gitea runs `.gitea/workflows/ci.yml` for every push and its `deploy` job ships
beta and main. Status needs no token: commit statuses, deploy evidence
artifacts and the sites' /healthz and /readyz are all public. The failure
contract is "Release status from Gitea" in docs/RELEASE_PIPELINE_FAILURES.md.
"""
from __future__ import annotations

import io
import re
import urllib.parse
import zipfile

import release_support as support
from release_support import ReleaseError
from rollback_policy import PolicyError, strict_json

# (branch, lane, repository variable that pauses the lane's deploy job)
LANES = [('beta', 'beta', 'HELM_BETA_DEPLOY_PAUSED'),
         ('main', 'production', 'HELM_PRODUCTION_DEPLOY_PAUSED')]
CHECKS = ('checks', 'browser', 'race', 'container')
JOBS = (*CHECKS, 'deploy')
WAITING = {'', 'pending'}
IMAGE = re.compile(r'(?:ghcr\.io/kanterlabs/helm|gitea\.home\.shanekanterman\.dev/kanterlabs/helm)'
                   r'@sha256:[0-9a-f]{64}\Z')
ARCHIVE_LIMIT = 64_000


def web_link(target):
    """Gitea reports job links relative to its web root."""
    if not isinstance(target, str) or not target:
        return ''
    if target.startswith(('https://', 'http://')):
        return target
    api = support.GITEA_API
    return (api.split('/api/v1/')[0] if '/api/v1/' in api else api) + target


def job_states(runtime, sha):
    """Latest state and job link for each required push context on this exact commit."""
    payload = runtime.request(f'{support.GITEA_API}/commits/{sha}/status?limit=50')
    entries = payload.get('statuses') if isinstance(payload, dict) else None
    if not isinstance(entries, list):
        raise ReleaseError('Gitea returned an unexpected commit status shape')
    contexts = {f'Helm CI / {job} (push)': job for job in JOBS}
    states = {}
    for entry in entries:
        job = contexts.get(entry.get('context')) if isinstance(entry, dict) else None
        if job:
            states[job] = (str(entry.get('status') or ''), web_link(entry.get('target_url')))
    return states


def deploy_evidence(runtime, sha):
    """Return (evidence, reason it is unavailable). Evidence artifacts expire after a week."""
    name = f'helm-deploy-{sha}'
    try:
        listing = runtime.request(f'{support.GITEA_API}/actions/artifacts?' + urllib.parse.urlencode({'name': name}))
    except ReleaseError as error:
        return None, f'artifact listing failed ({error})'
    artifacts = listing.get('artifacts') if isinstance(listing, dict) else None
    if not isinstance(artifacts, list):
        return None, 'artifact listing has an unexpected shape'
    current = [item for item in artifacts if isinstance(item, dict) and item.get('name') == name and not item.get('expired')]
    if not current:
        return None, 'expired or never uploaded'
    url = max(current, key=lambda item: str(item.get('created_at', ''))).get('archive_download_url')
    # Only follow download links back into the Gitea API this command already trusts.
    if not isinstance(url, str) or not url.startswith(support.GITEA_API + '/actions/artifacts/'):
        return None, 'download link points outside the Gitea API'
    try:
        with zipfile.ZipFile(io.BytesIO(runtime.request_bytes(url, ARCHIVE_LIMIT, redirect_prefix=url + '/'))) as archive:
            entry = archive.getinfo('deployment.json')
            if entry.file_size > support.FILE_LIMIT:
                return None, 'deployment.json is oversized'
            value = strict_json(archive.read(entry).decode())
    except ReleaseError as error:
        return None, f'download failed ({error})'
    except (zipfile.BadZipFile, KeyError, UnicodeDecodeError, PolicyError):
        return None, 'deployment.json is missing or invalid'
    if not isinstance(value, dict):
        return None, 'deployment.json is not an object'
    return value, ''


def evidence_problem(evidence, lane, sha):
    if evidence.get('revision') != sha:
        return f'evidence records revision {str(evidence.get("revision"))[:12]}'
    if evidence.get('lane') != lane:
        return f'evidence records lane {evidence.get("lane")}'
    if evidence.get('status') not in ('deployed', 'already-current'):
        return f'evidence reports status {evidence.get("status")}'
    if not isinstance(evidence.get('image'), str) or not IMAGE.fullmatch(evidence['image']):
        return 'evidence image is not an immutable Helm registry digest'
    return ''


def live_revision(runtime, lane):
    """Return (revision both health endpoints agree on, problem)."""
    site = support.SITES[lane]
    revisions = []
    for endpoint in ('healthz', 'readyz'):
        try:
            value = runtime.request(f'{site}/{endpoint}')
        except ReleaseError:
            return '', f'{site} could not be reached'
        if not isinstance(value, dict) or value.get('service') != 'helm' or value.get('status') != 'ok':
            return '', f'{site}/{endpoint} is not healthy'
        if endpoint == 'readyz' and value.get('ready') is not True:
            return '', f'{site} is not ready'
        revisions.append(value.get('revision'))
    if revisions[0] != revisions[1] or not isinstance(revisions[0], str):
        return '', f'{site} reports inconsistent revisions'
    return revisions[0], ''


def lane_report(runtime, branch, lane, pause_variable):
    """Lines describing one lane, starting with its verdict."""
    sha = runtime.ref('gitea', branch)
    if not sha:
        return [f'{branch}: missing on Gitea', '  Unknown: Gitea has no such branch.']
    lines = [f'{branch} ({lane}): {sha}']
    try:
        mirror = runtime.ref('origin', branch)
    except ReleaseError:
        mirror = 'unreachable'
    notes = [] if mirror == sha else [f'  GitHub mirror: {mirror[:12] or "missing"} (Gitea is canonical)']
    try:
        states = job_states(runtime, sha)
    except ReleaseError as error:
        return lines + [f'  Unknown: Gitea CI status unavailable ({error}).'] + notes
    summary = '  Jobs: ' + ', '.join(f'{job} {states.get(job, ("not reported",))[0] or "not reported"}' for job in JOBS)
    failed = [job for job in CHECKS if states.get(job, ('',))[0] not in WAITING | {'success'}]
    waiting = [job for job in CHECKS if states.get(job, ('',))[0] in WAITING]
    deploy_state, deploy_link = states.get('deploy', ('', ''))
    if failed:
        verdict = ['  CI failed: ' + ', '.join(failed) + '.'] + [f'    {job}: {states[job][1]}' for job in failed if states[job][1]]
    elif waiting:
        verdict = ['  CI running: waiting for ' + ', '.join(waiting) + '.']
    elif deploy_state in ('', 'skipped'):
        verdict = [f'  Deploy not run: CI passed but the deploy job has not run. It may be queued, '
                   f'or paused by the {pause_variable} repository variable.']
    elif deploy_state == 'pending':
        verdict = ['  Deploying: CI passed and the deploy job is running.']
    elif deploy_state != 'success':
        verdict = [f'  Deploy failed: the deploy job ended as {deploy_state}.'] + ([f'    deploy: {deploy_link}'] if deploy_link else [])
    else:
        revision, problem = live_revision(runtime, lane)
        evidence, unavailable = deploy_evidence(runtime, sha)
        contradiction = evidence_problem(evidence, lane, sha) if evidence is not None else ''
        if problem:
            verdict = [f'  Not live: {problem}.']
        elif revision != sha:
            verdict = [f'  Not live: {support.SITES[lane]} serves {revision[:12]}, not this revision.']
        elif contradiction:
            verdict = [f'  Not live: the deploy job passed but its {contradiction}.']
        else:
            verdict = [f'  Deployed: {support.SITES[lane]} serves this revision and is ready.']
            notes.append(f'  Image: {evidence["image"]}' if evidence is not None
                         else f'  Evidence: unavailable ({unavailable}); CI, deploy and the live site agree.')
    run = next((link.rsplit('/jobs/', 1)[0] for _, link in states.values() if '/jobs/' in link), '')
    return lines + verdict + [summary] + ([f'  Run: {run}'] if run else []) + notes


def status(runtime):
    for branch, lane, pause_variable in LANES:
        try:
            lines = lane_report(runtime, branch, lane, pause_variable)
        except ReleaseError as error:
            lines = [f'{branch} ({lane}):', f'  Unknown: {error}.']
        print('\n'.join(lines) + '\n')
    print('Status reads Gitea only and needs no token. prepare-release and finish-release')
    print('still read GitHub Actions evidence; until they move to Gitea, promote beta')
    print('with a Gitea pull request into main. See docs/RELEASING.md.')
