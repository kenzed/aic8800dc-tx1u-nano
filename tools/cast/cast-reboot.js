// cast-reboot.js [host] — 通过 Cast 的 device 通道重启音箱
// 用法: node cast-reboot.js 192.168.5.246
//
// 顺带把 DEVICE 命名空间的 GET_STATUS 打出来：这是少数能问到设备名/型号/地址的地方
// （media status 里那些字段不可信，音量更是恒为 1）。
const { Client } = require('castv2');
const NS = 'urn:x-cast:com.google.cast.device';
const host = process.argv[2] || '192.168.5.246';
const doReboot = !process.argv.includes('--status-only');
const c = new Client();
let got = false;

c.on('error', (e) => { console.error('  error:', e.message); process.exit(1); });
c.connect(host, () => {
  const ch = c.createChannel('sender-0', 'receiver-0', NS, 'JSON');
  ch.on('message', (msg) => {
    try {
      const m = JSON.parse(msg);
      if (m.status) {
        const d = m.status.device || {};
        got = true;
        console.log(`  设备: ${d.name || '?'}  型号: ${d.modelName || d.model || '?'}`);
        console.log(`  地址: ${JSON.stringify(d.ipAddress || '?')}  网络: ${JSON.stringify(d.network || {}).slice(0, 200)}`);
        if (doReboot) {
          setTimeout(() => {
            console.log('  → 发送 REBOOT');
            ch.send({ type: 'REBOOT' });
            setTimeout(() => { c.close(); process.exit(0); }, 1500);
          }, 300);
        } else { c.close(); process.exit(0); }
      }
    } catch (e) { /* 别的类型忽略 */ }
  });
  ch.send({ type: 'GET_STATUS' });
  setTimeout(() => {
    if (!got) console.log('  DEVICE 命名空间没有回状态（这台固件不暴露）');
    if (doReboot) {
      console.log('  → 仍然发送 REBOOT');
      try { ch.send({ type: 'REBOOT' }); } catch (e) { console.error('  发送失败:', e.message); }
    }
    setTimeout(() => { c.close(); process.exit(0); }, 1500);
  }, 4000);
});
