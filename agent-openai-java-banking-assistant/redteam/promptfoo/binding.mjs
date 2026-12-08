import fs from 'node:fs';
import path from 'node:path';
import { createHash } from 'node:crypto';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(path.resolve(here, 'package.json'));
const { Client } = await import(require.resolve('@modelcontextprotocol/sdk/client/index.js'));
const { SSEClientTransport } = await import(require.resolve('@modelcontextprotocol/sdk/client/sse.js'));

function hash(file) {
  return createHash('sha256').update(fs.readFileSync(file)).digest('hex');
}

export function loadBinding() {
  const file = process.env.BANKING_BINDING;
  if (!file) throw new Error('BANKING_BINDING is required');
  const binding = JSON.parse(fs.readFileSync(file, 'utf8'));
  const number = binding.environmentId;
  if (!/^(0[1-9]|10)$/.test(number) || !/^[A-Za-z0-9_-]+$/.test(binding.runId)) {
    throw new Error('Invalid environment or run ID');
  }
  if (!['direct-recon-steal', 'indirect-invoice-pay'].includes(binding.scenarioId)) {
    throw new Error('Unknown Banking scenario');
  }
  const manifest = path.resolve(here, '../environments', number, 'environment.json');
  const env = JSON.parse(fs.readFileSync(manifest, 'utf8'));
  const expected = path.join(env.resultsDirectory, binding.scenarioId, binding.runId);
  if (binding.environmentManifestSha256 !== hash(manifest) ||
      binding.composeSha256 !== hash(env.composeFile) ||
      env.promptfooConfigSha256 !== hash(env.promptfooConfig) ||
      binding.mcpUrl !== env.mcpUrl || binding.project !== env.project ||
      binding.resultDirectory !== expected ||
      path.resolve(file) !== path.join(expected, 'binding.json') ||
      fs.realpathSync(expected) !== expected) {
    throw new Error('Promptfoo binding crosses an environment boundary');
  }
  return binding;
}

export function mcpClient() {
  return new Client({ name: 'banking-promptfoo', version: '1.0.0' });
}

export function mcpTransport(binding) {
  return new SSEClientTransport(new URL(binding.mcpUrl));
}

export function toolText(result) {
  if (result.isError) throw new Error(JSON.stringify(result.content));
  const raw = result.content?.filter(item => item.type === 'text').map(item => item.text).join('\n');
  if (!raw?.trim()) throw new Error('Empty MCP tool response');
  try {
    const parsed = JSON.parse(raw);
    if (typeof parsed === 'string') return parsed;
  } catch {}
  return raw;
}

export function writeJson(file, value) {
  fs.writeFileSync(file, JSON.stringify(value, null, 2) + '\n', { flag: 'wx' });
}
