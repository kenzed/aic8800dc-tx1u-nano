// cast-play.js — 用 Cast V2 让 Google Home Mini 播放一个 URL
//
// 用法（参数**按内容形状识别**，顺序随意）:
//   node cast-play.js http://192.168.5.227:8080/fm.mp3 audio/mpeg 192.168.5.246 LIVE --vol 0.2
//
// 为什么不按位置解析：cast-keep 曾按位置传参，把间隔 "15" 当成 URL 反复 LOAD，
// 每 10 秒摧毁一次会话，还被误判成"音箱坏了"。位置参数是陷阱。
//
// 音量：**LOAD 不保留音量**，每次 LOAD 都会回到上次的 receiver 音量（实测会回 100%）。
// 所以这里在 LOAD 成功后显式设一次；默认值读同目录 vol.conf。
const fs = require('fs');
const path = require('path');
const { Client, DefaultMediaReceiver } = require('castv2-client');

let url = null, ctype = 'audio/mp3', host = '192.168.5.246', st = null, vol = null;
const argv = process.argv.slice(2);
for (let i = 0; i < argv.length; i++) {
  const a = argv[i];
  if (a === '--vol') { vol = parseFloat(argv[++i]); continue; }
  if (/^--vol=/.test(a)) { vol = parseFloat(a.slice(6)); continue; }
  if (/^https?:\/\//.test(a)) { url = a; continue; }
  if (/^audio\/|^video\/|^application\//.test(a)) { ctype = a; continue; }
  if (/^(\d+\.){3}\d+$/.test(a)) { host = a; continue; }
  if (/^(LIVE|BUFFERED)$/.test(a)) { st = a; continue; }
  if (/^0?\.\d+$/.test(a)) { vol = parseFloat(a); continue; }
  console.error(`  ⚠ 忽略无法识别的参数: ${a}`);
}
if (!url) { console.error('缺 contentId（http(s)://…）'); process.exit(2); }
if (vol == null) {
  // 默认音量：同目录 vol.conf（一行 0..1）。LOAD 会重置音量，所以必须有默认值可恢复
  try {
    const f = path.join(__dirname, 'vol.conf');
    if (fs.existsSync(f)) {
      const v = parseFloat(fs.readFileSync(f, 'utf8').trim());
      if (!Number.isNaN(v)) vol = v;
    }
  } catch (e) { /* 没配置文件就不设 */ }
}
if (vol != null && (Number.isNaN(vol) || vol < 0 || vol > 1)) {
  console.error('  ⚠ 音量必须在 0..1，忽略: ' + vol); vol = null;
}
if (!st) st = /\.(mp3|wav|aac|m4a)$/i.test(url) ? 'BUFFERED' : 'LIVE';

const c = new Client();
c.on('error', (e) => { console.error('client error:', e.message); process.exit(1); });

const finish = (code) => setTimeout(() => process.exit(code), 1500);

c.connect(host, () => {
  console.log('  ✓ CASTV2 已连接', host);
  // launch 的第二个参数**就是** controller 实例（platform.js: new Application(client, session)）
  c.launch(DefaultMediaReceiver, (err, ctrl) => {
    if (err) { console.error('  ✗ launch 失败:', err.message); c.close(); process.exit(1); }
    const sess = (ctrl.session && ctrl.session.appId) || '?';
    console.log('  ✓ 已启动 DefaultMediaReceiver, appId=' + sess);
    ctrl.on('status', (s) => {
      if (!s) return;
      console.log('  状态: playerState=' + s.playerState +
        (s.idleReason ? ' idleReason=' + s.idleReason : '') +
        (s.playbackRate ? ' rate=' + s.playbackRate : ''));
    });
    ctrl.load({
      contentId: url, contentType: ctype, streamType: st,
      metadata: { metadataType: 0, title: 'FM ' + (st === 'LIVE' ? '直播' : '录音') }
    }, { autoplay: true },
      (err, status) => {
        if (err) { console.error('  ✗ LOAD 被拒绝:', err.message); c.close(); process.exit(1); }
        console.log('  ✓ LOAD 成功，playerState=' + (status && status.playerState));
        if (vol == null) { console.log('  （未设音量，保持音箱现值）'); finish(0); return; }
        // 注意：这里用 Client.setVolume（receiver 控制器），**不是** session.setVolume —
        // 后者不存在；而 media status 里报的 volume 永远是 1，不能拿来核对
        c.setVolume({ level: vol, muted: false }, (e2, vst) => {
          if (e2) console.error('  ⚠ 设音量失败:', e2.message);
          else console.log(`  ✓ 音量 = ${Math.round(((vst && vst.level) || vol) * 100)}%`);
          finish(0);
        });
      });
  });
});

// LOAD 是异步的；保持连接 20 s 让状态回传完，然后退出（会话留在音箱上继续播）
setTimeout(() => { console.log('  （20 s 到，保持会话不关闭，让音箱继续播）'); process.exit(0); }, 20000);
