// cast-stop.js — 停掉音箱上正在播的东西并关闭 receiver
const { Client, DefaultMediaReceiver } = require('castv2-client');
const host = process.argv[2] || '192.168.5.246';
const c = new Client();
c.on('error', (e) => { console.error('  error:', e.message); process.exit(1); });
// 注意：Client.stop() 走的是 PlatformSender.stop()，那个实现有 bug
// （application.close is not a function）。停"媒体"要用 media controller 的 stop()。
c.connect(host, () => {
  c.launch(DefaultMediaReceiver, (err, player) => {
    if (err) { console.error('  连不上 receiver:', err.message); c.close(); process.exit(1); }
    // 没有媒体会话时库会读 null.mediaSessionId 直接抛异常，先看状态
    player.getStatus((e2, st) => {
      const ps = st && st.playerState;
      if (e2) { console.error('  取状态失败:', e2.message); }
      if (!st || ps === 'IDLE' || ps === undefined) {
        console.log('  ✓ 本来就没在播（playerState=' + (ps || 'null') + '）');
        c.close(); process.exit(0);
      }
      player.stop((err2) => {
        if (err2) console.error('  stop 失败:', err2.message);
        else console.log('  ✓ 已停止播放（原状态 ' + ps + '）');
        c.close();
        process.exit(err2 ? 1 : 0);
      });
    });
  });
});
