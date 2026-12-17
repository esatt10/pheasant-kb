// One prewarmed child serves exactly one request, then dies with its data.
const net = require('node:net');
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const socket = '/run/pheasant-tables/query.sock';
try { fs.unlinkSync(socket); } catch (error) { if (error.code !== 'ENOENT') throw error; }
let slot = null;
let warmFailures = 0;

function deliver(current) {
  const payload = current.assigned.input;
  current.child.stdin.end(payload, () => {
    payload.fill(0);
    current.assigned.input = null;
  });
}

function warm() {
  if (warmFailures >= 3) return;
  const child = spawn(process.execPath, ['--max-old-space-size=256', '/worker/calculate.cjs'], {
    stdio: ['pipe', 'pipe', 'ignore', 'ipc'], env: { PATH: '/usr/local/bin:/usr/bin:/bin' },
  });
  const current = { child, ready: false, assigned: null, output: [], size: 0, timer: null };
  slot = current;
  const warmTimer = setTimeout(() => child.kill('SIGKILL'), 30000);
  child.on('message', (message) => {
    if (!message || message.ready !== true) return;
    clearTimeout(warmTimer);
    current.ready = true;
    warmFailures = 0;
    if (current.assigned) deliver(current);
  });
  child.stdout.on('data', (part) => {
    current.size += part.length;
    if (current.size > 2_000_000) child.kill('SIGKILL');
    else current.output.push(part);
  });
  child.on('error', () => child.kill('SIGKILL'));
  child.on('close', (code) => {
    clearTimeout(warmTimer);
    clearTimeout(current.timer);
    if (current.assigned && !current.assigned.client.destroyed) {
      current.assigned.client.end(code === 0 ? Buffer.concat(current.output) : '{"error":"calculation unavailable"}\n');
    }
    if (slot === current) slot = null;
    if (!current.ready) warmFailures += 1;
    // Never overlap two calculation processes in the 512 MiB worker container.
    setTimeout(warm, code === 0 ? 0 : 1000);
  });
}

warm();
net.createServer((client) => {
  client.setTimeout(27000, () => client.destroy());
  let chunks = [], size = 0, started = false;
  client.on('data', (data) => {
    if (started) return;
    size += data.length;
    if (size > 2_000_000) return client.destroy();
    chunks.push(data);
    if (!data.includes(10)) return;
    started = true;
    const current = slot;
    if (!current || current.assigned) return client.end('{"error":"calculation busy"}\n');
    current.assigned = { client, input: Buffer.concat(chunks) };
    current.timer = setTimeout(() => current.child.kill('SIGKILL'), 25000);
    client.on('close', () => current.child.kill('SIGKILL'));
    if (current.ready) deliver(current);
  });
}).listen(socket, () => fs.chmodSync(socket, 0o660));
