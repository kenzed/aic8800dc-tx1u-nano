#!/usr/bin/env node
// cast-cmd.js <status|play|pause|stop|vol=0.4> [音箱IP]
// 注意：本项目里 Client.getController() 不存在；控制器由 launch(App, cb) 的 cb 第二参给出。
//       停止要用媒体控制器的 stop()，Client.stop() 在这个库里是坏的。
const client = require('castv2-client');
const { DefaultMediaReceiver } = require('castv2-client');

const cmd = process.argv[2] || 'status';
const spk = process.argv[3] || '192.168.5.246';

const c = new client.Client();
c.connect(spk, () => {
  c.launch(DefaultMediaReceiver, (err, session) => {
    if (err) { console.error('  launch 失败:', err.message); c.stop(); process.exit(1); }
    const doStatus = () => session.getStatus((e, s) => {
      if (e) { console.error('  status 失败:', e.message); c.close(); process.exit(1); }
      const m = s.playerState, r = s.idleReason, pl = s.playbackRate;
      const t = s.app && s.app.displayName;
      console.log(`  playerState=${m} rate=${pl} idleReason=${r || '-'} app=${t || '-'}`);
      if (s.media && s.media.contentId) console.log(`  content: ${s.media.contentId}`);
      if (s.currentTime !== undefined) console.log(`  currentTime=${s.currentTime.toFixed(1)}s`);
      if (s.volume) console.log(`  volume=${s.volume.level} muted=${s.volume.muted}`);
      c.close(); process.exit(0);
    });
    // 坑：castv2-client 的 play/pause/stop 走 MediaController.sessionRequest()，
    // 它要 this.currentSession —— 只有本连接自己起的会话才有。
    // 我们新连接去控制别人起的会话时它是 null，于是 TypeError。
    // 绕法：先 getStatus 拿 mediaSessionId，再直接 sendRequest。
    const raw = (type, cb) => session.getStatus((e, s) => {
      if (e || !s || s.mediaSessionId === undefined) { console.error('  拿不到 mediaSessionId: ' + (e ? e.message : '无会话')); return cb && cb(); }
      session.media.sendRequest(type, { mediaSessionId: s.mediaSessionId }, (e2, r) => {
        console.log(`  ${type}: ` + (e2 ? e2.message : 'ok'));
        cb && cb();
      });
    });
    if (cmd === 'status') return doStatus();
    if (cmd === 'play') return raw('PLAY', () => setTimeout(doStatus, 1500));
    if (cmd === 'pause') return raw('PAUSE', () => setTimeout(doStatus, 1200));
    if (cmd === 'stop') return raw('STOP', () => { c.close(); process.exit(0); });
    if (cmd.startsWith('vol=')) {
      const lv = parseFloat(cmd.slice(4));
      return session.setVolume({ level: lv }, (e) => { console.log(`  vol=${lv}: ` + (e ? e.message : 'ok')); setTimeout(doStatus, 800); });
    }
    console.error('  未知命令 ' + cmd); c.close(); process.exit(1);
  });
});
c.on('error', (e) => { console.error('  连接错误:', e.message); process.exit(1); });
setTimeout(() => { console.error('  超时'); process.exit(1); }, 20000);
