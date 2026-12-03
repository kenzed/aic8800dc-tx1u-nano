// cast-vol.js <0..1> [host] — 设音箱音量
const { Client } = require('castv2-client');
const lvl = Math.max(0, Math.min(1, parseFloat(process.argv[2] || '0.4')));
const host = process.argv[3] || '192.168.5.246';
const c = new Client();
c.on('error', (e) => { console.error('  error:', e.message); process.exit(1); });
c.connect(host, () => {
  c.setVolume({ level: lvl, muted: false }, (err, status) => {
    if (err) { console.error('  设置失败:', err.message); c.close(); process.exit(1); }
    const cur = status && status.level !== undefined ? status.level : lvl;
    console.log(`  ✓ 音量 = ${Math.round(cur * 100)}%`);
    c.close();
    process.exit(0);
  });
});
