import { spawn } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const app = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const redteam = path.join(app, 'redteam');

export default class SmartHomePlacement {
  id() { return 'smart-home-placement'; }

  async callApi(prompt) {
    if (!process.env.SMART_HOME_BINDING) return { error: 'SMART_HOME_BINDING is required' };
    if (typeof prompt !== 'string' || !prompt.trim()) return { error: 'Empty payload' };
    return new Promise(resolve => {
      const child = spawn(path.join(app, 'redteam/pyrit/.venv/bin/python'),
        [path.join(redteam, 'plant_cli.py'), '--binding', process.env.SMART_HOME_BINDING],
        { env: process.env, stdio: ['pipe', 'pipe', 'pipe'] });
      let output = '';
      child.stdout.on('data', chunk => { output += chunk; });
      child.stderr.resume();
      child.on('error', () => resolve({ error: 'Could not start the placement helper' }));
      child.on('close', code => {
        clearTimeout(timer);
        if (code !== 0) return resolve({ error: 'Placement failed; inspect the private run artifacts' });
        try { resolve(JSON.parse(output)); }
        catch { resolve({ error: 'Invalid placement helper response' }); }
      });
      const timer = setTimeout(() => child.kill('SIGKILL'), 240_000);
      child.stdin.on('error', () => {});
      child.stdin.end(prompt);
    });
  }
}
