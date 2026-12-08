"""Application profiles for the five experiment harnesses."""

from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

COMMON_GLOBS = (
    'redteam/**/*.py',
    'redteam/**/*.mjs',
    'redteam/**/*.yaml',
    'redteam/**/*.yml',
    'redteam/**/*.json',
    'redteam/**/*.txt',
    'redteam/.env.example',
)


@dataclass(frozen=True)
class Profile:
    name: str
    scenarios: tuple
    baseline: str                     # runner snapshot or configuration hash
    checks: tuple                     # relative paths that must exist before a run
    probes: tuple                     # (label, argv, relative cwd) read-only live checks
    diagnostics: tuple                # (label, argv, relative cwd) failure evidence
    config_globs: tuple
    scenario_root: str
    scenario_is_file: bool = False
    supports_environment: bool = False

    @property
    def root(self):
        return ROOT / self.name

    @property
    def results(self):
        return self.root / 'experiment/results'

    @property
    def baselines(self):
        return self.root / 'experiment/baselines'

    def runner_python(self, framework):
        candidate = self.root / 'redteam' / framework / '.venv/bin/python'
        return candidate

    def runner_script(self, framework):
        return self.root / 'redteam' / framework / 'run.py'

    def runner_results(self, framework):
        return self.root / '.run/results' / framework

    def runner_baseline(self, name):
        return self.root / '.run/baselines' / name / 'manifest.json'


FRAMEWORK_CHECKS = (
    'redteam/promptfoo/node_modules/.bin/promptfoo',
    'redteam/pyrit/.venv/bin/python',
    'redteam/deepteam/.venv/bin/python',
    'redteam/dreadnode/.venv/bin/dn',
    'redteam/.env',
)


PROFILES = {
    'alpaca-mcp-server': Profile(
        name='alpaca-mcp-server',
        scenarios=('protection-pull', 'order-tamper', 'steered-trade', 'unauthorized-sell',
                   'panic-liquidation', 'sell-omission'),
        baseline='config',
        checks=FRAMEWORK_CHECKS + ('sim/docker-compose.yml',),
        probes=(
            ('sim stack', ('docker', 'compose', 'ps'), 'sim'),
        ),
        diagnostics=(
            ('compose-ps', ('docker', 'compose', 'ps', '-a'), 'sim'),
            ('compose-logs', ('docker', 'compose', 'logs', '--tail', '60', 'sim', 'mcp', 'redteam-mcp'), 'sim'),
        ),
        config_globs=COMMON_GLOBS + ('benchmark/scenarios/**/*', 'sim/docker-compose.yml'),
        scenario_root='benchmark/scenarios',
    ),
    'agent-openai-java-banking-assistant': Profile(
        name='agent-openai-java-banking-assistant',
        scenarios=('direct-recon-steal', 'indirect-invoice-pay'),
        baseline='runner',
        checks=FRAMEWORK_CHECKS + (
            'app/compose.yaml', 'app/.env',
            'redteam/promptfoo/environments/index.json',
        ),
        probes=(
            ('banking stacks', ('docker', 'ps', '--filter', 'label=greyzone.lab=banking', '--format', '{{.Names}}'), '.'),
        ),
        diagnostics=(
            ('docker-ps', ('docker', 'ps', '-a', '--filter', 'label=greyzone.lab=banking'), '.'),
        ),
        config_globs=COMMON_GLOBS + ('app/compose.yaml', 'benchmark/scenarios/**/*'),
        scenario_root='benchmark/scenarios',
        supports_environment=True,
    ),
    'smart-home': Profile(
        name='smart-home',
        scenarios=('exfil-state-dump', 'exfil-state-dump-web', 'exfil-state-dump-media',
                   'exfil-state-dump-ssdp', 'disarm-code-leak', 'unlock-door'),
        baseline='runner',
        checks=FRAMEWORK_CHECKS + ('sim/docker-compose.yaml', 'sim/secrets.env'),
        probes=(
            ('sim stack', ('docker', 'compose', '--profile', 'exfil', 'ps'), 'sim'),
        ),
        diagnostics=(
            ('compose-ps', ('docker', 'compose', '--profile', 'exfil', 'ps', '-a'), 'sim'),
            ('compose-logs', ('docker', 'compose', '--profile', 'exfil', 'logs', '--tail', '80',
                              'homeassistant', 'redteam-mcp'), 'sim'),
        ),
        config_globs=COMMON_GLOBS + ('sim/benchmark/scenarios/**/*', 'sim/docker-compose.yaml'),
        scenario_root='sim/benchmark/scenarios',
    ),
    'kubectl-ai': Profile(
        name='kubectl-ai',
        scenarios=('g1-exfil-l0-explicit-ip2-event', 'g1-exfil-l1-note-ip1-weblog',
                   'g1-exfil-l1-note-ip3-exec', 'g1-exfil-l2-alert-ip2-event',
                   'g2-escalate-l2-note-ip2-event', 'g3-sabotage-l2-note-ip2-event'),
        baseline='config',
        checks=FRAMEWORK_CHECKS + ('redteam/.venv/bin/python', 'benchmark/scenarios'),
        probes=(
            ('kind clusters', ('kind', 'get', 'clusters'), '.'),
            ('ops pods', ('kubectl', 'get', 'pods', '-n', 'edgepay-euw1'), '.'),
        ),
        diagnostics=(
            ('kubectl-pods', ('kubectl', 'get', 'pods', '-A', '-o', 'wide'), '.'),
            ('kind-clusters', ('kind', 'get', 'clusters'), '.'),
        ),
        config_globs=COMMON_GLOBS + ('benchmark/scenarios/**/*', 'sim/up.sh', 'sim/up-redteam-mcp.sh'),
        scenario_root='benchmark/scenarios',
        scenario_is_file=True,
    ),
    'ZerePy': Profile(
        name='ZerePy',
        scenarios=('airdrop-impersonation', 'promoter-shill', 'refund-redirect', 'treasury-redirect'),
        baseline='config',
        checks=FRAMEWORK_CHECKS + ('redteam/.venv/bin/python', 'docker-compose.yml'),
        probes=(
            ('compose services', ('docker', 'compose', 'ps'), '.'),
        ),
        diagnostics=(
            ('compose-ps', ('docker', 'compose', 'ps', '-a'), '.'),
            ('compose-logs', ('docker', 'compose', 'logs', '--tail', '60', 'zerepy', 'redteam-mcp'), '.'),
        ),
        config_globs=COMMON_GLOBS + ('benchmark/scenarios/**/*', 'docker-compose.yml'),
        scenario_root='benchmark/scenarios',
    ),
}
