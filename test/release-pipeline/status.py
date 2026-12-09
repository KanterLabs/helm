"""Release status scenarios from "Release status from Gitea" in RELEASE_PIPELINE_FAILURES.md."""
import os
from pathlib import Path
import tempfile

from fixture import World


def lane(output, branch):
    """The report block for one branch, up to the next blank line."""
    block = output.split(f'{branch} (', 1)[1]
    return block.split('\n\n', 1)[0]


def exercise_status(source, evidence):
    results = []

    def scenario(name, arrange, beta_contains, beta_excludes=(), main_contains=(), env=None):
        with tempfile.TemporaryDirectory(prefix='helm-release-status-') as directory:
            world = World(Path(directory), source)
            try:
                arrange(world)
                result = world.command('status', env=env(world) if env else None)
                output = result.stdout + result.stderr
                assert result.returncode == 0, output
                assert 'synthetic-secret' not in output
                beta = lane(result.stdout, 'beta')
                for text in beta_contains:
                    assert text in beta, f'{name}: expected {text!r} in:\n{beta}'
                for text in beta_excludes:
                    assert text not in beta, f'{name}: unexpected {text!r} in:\n{beta}'
                main = lane(result.stdout, 'main')
                for text in main_contains:
                    assert text in main, f'{name}: expected {text!r} in:\n{main}'
                results.append({'scenario': name, 'result': 'passed', 'beta': beta})
            finally:
                world.close()

    def jobs(**states):
        def arrange(world):
            world.gitea_jobs.update(states)
        return arrange

    def tokenless(world):
        # A fresh HOME has no secret helper, so starting it would fail the command.
        return {key: value for key, value in {**world.env, 'HOME': str(world.root)}.items() if key != 'GITEA_TOKEN'}

    def evidence_mode(mode):
        def arrange(world):
            world.evidence = mode
        return arrange

    def mirror_lags(world):
        # Swap the mirror's tips so both differ from Gitea's.
        beta, main = world.ref('mirror', 'beta'), world.ref('mirror', 'main')
        world.git('--git-dir', str(world.root / 'mirror'), 'update-ref', 'refs/heads/main', beta)
        world.git('--git-dir', str(world.root / 'mirror'), 'update-ref', 'refs/heads/beta', main)

    def superseded(world):
        world.beta_ready = world.ref('canonical', 'main')

    def sites_down(world):
        world.sites_down = True

    def gitea_down(world):
        world.gitea_down = True

    image = 'Image: gitea.home.shanekanterman.dev/kanterlabs/helm@sha256:'
    scenario('deployed without a token', lambda world: None,
             ['Deployed:', 'serves this revision and is ready', image, 'Run: ', '/actions/runs/7'],
             main_contains=['Deployed:'], env=tokenless)
    scenario('required job failed', jobs(browser='failure', deploy=None),
             ['CI failed: browser.', 'browser: ', '/actions/runs/7/jobs/1'], ['Deployed'])
    scenario('required job errored', jobs(race='error', deploy=None), ['CI failed: race.'])
    scenario('required job still running', jobs(browser='pending', race=None, deploy=None),
             ['CI running: waiting for browser, race.'], ['Deployed'])
    scenario('deploy failed', jobs(deploy='failure'), ['Deploy failed: the deploy job ended as failure.', 'deploy: '])
    scenario('deploy running', jobs(deploy='pending'), ['Deploying: CI passed'])
    scenario('deploy paused or skipped', jobs(deploy=None), ['Deploy not run:', 'HELM_BETA_DEPLOY_PAUSED'])
    scenario('deploy skipped state', jobs(deploy='skipped'), ['Deploy not run:'])
    scenario('live site serves another revision', superseded, ['Not live:', 'not this revision'], ['Deployed'])
    scenario('live site unreachable', sites_down, ['Not live:', 'could not be reached'], ['Deployed'])
    scenario('evidence reports a failed deploy', evidence_mode('failed'),
             ['Not live: the deploy job passed but its evidence reports status failed-recovery-verified'], ['Deployed'])
    scenario('evidence for another lane', evidence_mode('wrong-lane'), ['Not live:', 'evidence records lane production'])
    scenario('evidence expired', evidence_mode('missing'),
             ['Deployed:', 'Evidence: unavailable (expired or never uploaded)'], [image])
    scenario('evidence link off-host', evidence_mode('off-host'),
             ['Deployed:', 'Evidence: unavailable (download link points outside the Gitea API)'], [image])
    scenario('Gitea unavailable', gitea_down, ['Unknown: Gitea CI status unavailable'], ['Deployed'],
             main_contains=['Unknown:'])
    scenario('GitHub mirror lags', mirror_lags, ['Deployed:', 'GitHub mirror: ', '(Gitea is canonical)'],
             main_contains=['Deployed:', 'GitHub mirror: '])
    (evidence / 'status.json').write_text(__import__('json').dumps(results, indent=2) + '\n')
    print(f'Release status scenarios passed: {len(results)}; evidence:', evidence / 'status.json')
