from pathlib import Path
import re
import subprocess
import sys
import unittest


REPO = Path(__file__).resolve().parents[1]
README = REPO / 'README.md'
CONTRACT_CLI = REPO / 'plugins/drive-contract/scripts/contract.py'


def slugify_github(heading):
    text = heading.strip().lower()
    text = re.sub(r'`([^`]*)`', r'\1', text)
    text = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', text)
    text = re.sub(r'[^\w\s-]', '', text)
    text = re.sub(r'\s+', '-', text)
    return text.strip('-')


def markdown_headings(path):
    slugs = set()
    in_fence = False
    for line in path.read_text(encoding='utf-8').splitlines():
        if line.strip().startswith('```'):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = re.match(r'^#{1,6}\s+(.+)$', line)
        if match:
            slugs.add(slugify_github(match.group(1)))
    return slugs


def cli_subcommands():
    out = subprocess.check_output([sys.executable, str(CONTRACT_CLI), '--help'], text=True)
    match = re.search(r'\{([a-z,-]+)\}', out)
    if not match:
        raise AssertionError(f'Could not parse subcommands from contract.py --help:\n{out}')
    return set(match.group(1).split(','))


class ReadmeAccuracy(unittest.TestCase):
    def test_links_and_anchors_resolve(self):
        text = README.read_text(encoding='utf-8')
        for label, target in re.findall(r'\[([^\]]+)\]\(([^)]+)\)', text):
            if target.startswith(('http://', 'https://', 'mailto:')):
                continue
            path_part, _, anchor = target.partition('#')
            target_file = README if not path_part else (REPO / path_part)
            self.assertTrue(
                target_file.exists(),
                f'Broken README link [{label}]({target}): {target_file} does not exist',
            )
            if anchor and target_file.suffix == '.md':
                slugs = markdown_headings(target_file)
                self.assertIn(
                    anchor,
                    slugs,
                    f'Broken README anchor [{label}]({target}): #{anchor} not in {sorted(slugs)}',
                )

    def test_cli_subcommands_exist(self):
        text = README.read_text(encoding='utf-8')
        subcommands = cli_subcommands()
        for cmd in re.findall(r'contract\.py(?:\s+--[\w-]+(?:\s+\S+)?)*\s+([a-z][a-z0-9_-]*)', text):
            self.assertIn(cmd, subcommands, f'README references unknown contract.py subcommand: {cmd}')

    def test_public_clone_and_core_workflows_documented(self):
        text = README.read_text(encoding='utf-8')
        self.assertIn('https://github.com/lekt9/contract-graph.git', text)
        fence_count = sum(1 for line in text.splitlines() if line.strip().startswith('```'))
        self.assertEqual(fence_count % 2, 0, f'Unbalanced code fences in README.md ({fence_count})')
        for required in ('service install', 'view --open', 'verifier_inputs'):
            self.assertIn(required, text, f'README.md should document {required}')
