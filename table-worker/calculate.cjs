// One request per isolated process. Only the validated aggregate grammar is
// accepted here. Never evaluate user SQL or convert decimal values to floats.
if (process.send) process.send({ready: true});
let input = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', (chunk) => { input += chunk; if (input.length > 2_000_000) process.exit(1); });
process.stdin.on('end', () => {
  try {
    const data = JSON.parse(input);
    if (!Array.isArray(data.rows) || data.rows.length > 10000 || !Number.isInteger(data.width) || data.width < 1 || data.width > 32) throw Error();
    if (!['count', 'sum', 'avg'].includes(data.op)) throw Error();
    const validIndex = (n) => Number.isInteger(n) && n >= 0 && n < data.width;
    if (data.op !== 'count' && !validIndex(data.column)) throw Error();
    const filters = data.filters || [];
    if (!Array.isArray(filters) || filters.length > 5 || filters.some(f => !validIndex(f.column) || typeof f.value !== 'string' || f.value.length > 4096)) throw Error();
    const rows = [];
    let total = 0n;
    let count = 0;
    for (const row of data.rows) {
      if (!Number.isSafeInteger(row.number) || !Array.isArray(row.cells) ||
          row.cells.length !== data.width ||
          row.cells.some(c => c !== null && (typeof c !== 'string' || c.length > 4096))) throw Error();
      const cell = data.op === 'count' ? null : row.cells[data.column];
      // Same input domain as DECIMAL(38,9). At most 10,000 terms, each
      // with at most 20 integer digits, so the sum fits the receipt precision.
      if (cell && !/^-?(?:0|[1-9]\d{0,19})(?:\.\d{1,9})?$/.test(cell)) throw Error();
      if (!filters.every(f => row.cells[f.column] === f.value)) continue;
      rows.push(row.number);
      if (!cell) continue;
      const [whole, fraction = ''] = cell.split('.');
      total += BigInt(whole + fraction.padEnd(9, '0'));
      count++;
    }
    rows.sort((a, b) => a - b);
    const digits = (total < 0n ? -total : total).toString().padStart(10, '0');
    const decimal = (total < 0n ? '-' : '') + digits.slice(0, -9) + '.' + digits.slice(-9);
    const answer = data.op === 'count' ? String(rows.length) : count ? decimal : null;
    const numericCount = data.op === 'avg' ? String(count) : null;
    process.stdout.write(JSON.stringify({value: answer, rows, operation: data.op, numeric_count: numericCount}) + '\n');
  } catch (_) { process.stderr.write('calculation failed\n'); process.exitCode = 1; }
  finally { if (process.connected) process.disconnect(); }
});
