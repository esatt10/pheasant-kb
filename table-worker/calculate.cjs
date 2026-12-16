// Only this fixed grammar reaches DuckDB. Client SQL is never executed here.
const path = require('node:path');
const duck = require('@duckdb/duckdb-wasm/blocking');
const ready = (async () => {
  const dist = path.dirname(require.resolve('@duckdb/duckdb-wasm/dist/duckdb-mvp.wasm'));
  const db = await duck.createDuckDB({mvp:{mainModule:path.join(dist,'duckdb-mvp.wasm'),mainWorker:''}},new duck.VoidLogger(),duck.NODE_RUNTIME);
  await db.instantiate();
  if (process.send) process.send({ready: true});
  return db;
})();
let input = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', (chunk) => { input += chunk; if (input.length > 2_000_000) process.exit(1); });
process.stdin.on('end', async () => {
  try {
    const data = JSON.parse(input);
    if (!Array.isArray(data.rows) || data.rows.length > 10000 || !Number.isInteger(data.width) || data.width < 1 || data.width > 32) throw Error();
    if (!['count', 'sum', 'avg'].includes(data.op)) throw Error();
    const validIndex = (n) => Number.isInteger(n) && n >= 0 && n < data.width;
    if (data.op !== 'count' && !validIndex(data.column)) throw Error();
    const filters = data.filters || [];
    if (!Array.isArray(filters) || filters.length > 5 || filters.some(f => !validIndex(f.column) || typeof f.value !== 'string' || f.value.length > 4096)) throw Error();
    const db = await ready;
    const conn = db.connect();
    conn.query('SET enable_external_access=false');
    const cols = Array.from({length:data.width}, (_,i) => `c${i} VARCHAR`).join(',');
    conn.query(`CREATE TABLE data (row_number INTEGER, ${cols})`);
    const literal = (value) => value === null ? 'NULL' : `'${String(value).replaceAll("'", "''")}'`;
    for (const row of data.rows) {
      if (!Number.isInteger(row.number) || !Array.isArray(row.cells) || row.cells.length !== data.width || row.cells.some(c => c !== null && (typeof c !== 'string' || c.length > 4096))) throw Error();
      conn.query(`INSERT INTO data VALUES (${row.number},${row.cells.map(literal).join(',')})`);
    }
    const where = filters.length ? ' WHERE ' + filters.map(f => `c${f.column}=${literal(f.value)}`).join(' AND ') : '';
    if (data.op !== 'count' && data.rows.some(row => row.cells[data.column] !== null &&
      !/^-?(?:0|[1-9]\d{0,19})(?:\.\d{1,9})?$/.test(row.cells[data.column]))) throw Error();
    const aggregate = data.op === 'count' ? 'CAST(count(*) AS VARCHAR)' :
      `CAST(sum(CAST(c${data.column} AS DECIMAL(38,9))) AS VARCHAR)`;
    const answer = conn.query(`SELECT ${aggregate} AS value FROM data${where}`).toArray()[0].toJSON().value;
    const numericCount = data.op === 'avg' ? conn.query(`SELECT CAST(count(c${data.column}) AS VARCHAR) AS n FROM data${where}`).toArray()[0].toJSON().n : null;
    const rows = conn.query(`SELECT row_number FROM data${where} ORDER BY row_number`).toArray().map(x => x.toJSON().row_number);
    process.stdout.write(JSON.stringify({value: answer, rows, operation: data.op, numeric_count: numericCount}) + '\n');
    conn.close();
  } catch (_) { process.stderr.write('calculation failed\n'); process.exitCode = 1; }
  finally { if (process.connected) process.disconnect(); }
});
