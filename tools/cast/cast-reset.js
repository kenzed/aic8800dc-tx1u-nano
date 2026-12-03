#!/usr/bin/env node
// cast-reset.js — 在 receiver 层把 app 停掉（治"LOAD 一直 IDLE、源端一个字节都没被拉"）
// 依赖：Client 就是 PlatformSender（index.js: module.exports.Client = .../senders/platform），
//       连上之后 c.receiver 就是 ReceiverController，有 getSessions()/stop(sessionId)。
const client = require('castv2-client');
const SPK = process.argv[2] || '192.168.5.246';

const c = new client.Client();
c.on('error', (e) => { console.error('  连接错误:', e.message); process.exit(1); });
c.connect(SPK, () => {
  c.receiver.getSessions((err, sessions) => {
    if (err) { console.error('  getSessions 失败:', err.message); process.exit(1); }
    console.log('  当前会话: ' + (sessions || []).map(s => `${s.appId}(${s.displayName})`).join(', ') || '无');
    const list = sessions || [];
    if (!list.length) { console.log('  没有要停的会话'); process.exit(0); }
    let i = 0;
    const next = () => {
      if (i >= list.length) { console.log('  ✓ 全部已停止'); process.exit(0); }
      const s = list[i++];
      c.receiver.stop(s.sessionId, (e) => {
        console.log(`  stop ${s.appId}: ` + (e ? e.message : 'ok'));
        setTimeout(next, 800);
      });
    };
    next();
  });
});
setTimeout(() => { console.error('  超时'); process.exit(1); }, 25000);
