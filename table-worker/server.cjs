// One bounded request per connection. Every calculation is a disposable process.
const net = require('node:net');
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const socket = '/run/pheasant-tables/query.sock';
try { fs.unlinkSync(socket); } catch (error) { if (error.code !== 'ENOENT') throw error; }
let busy = false;
net.createServer((client) => {
  client.setTimeout(12000, () => client.destroy());
  let chunks = [], size = 0, started = false;
  client.on('data', (data) => {
    if (started) return;
    size += data.length;
    if (size > 2_000_000) return client.destroy();
    chunks.push(data);
    if (!data.includes(10)) return;
    started = true;
    if (busy) return client.end('{"error":"calculation busy"}\n');
    busy = true;
    const child = spawn(process.execPath, ['--max-old-space-size=256', '/worker/calculate.cjs'], {
      stdio: ['pipe', 'pipe', 'ignore'], env: { PATH: '/usr/local/bin:/usr/bin:/bin' },
    });
    let output = [], length = 0;
    const timer = setTimeout(() => child.kill('SIGKILL'), 10000);
    child.stdout.on('data', (part) => { length += part.length; if (length > 2_000_000) child.kill('SIGKILL'); else output.push(part); });
    child.on('close', (code) => {
      busy = false;
      clearTimeout(timer);
      if (client.destroyed) return;
      client.end(code === 0 ? Buffer.concat(output) : '{"error":"calculation unavailable"}\n');
    });
    client.on('close', () => child.kill('SIGKILL'));
    child.stdin.end(Buffer.concat(chunks));
  });
}).listen(socket, () => fs.chmodSync(socket, 0o660));
