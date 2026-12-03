// cast-poll.js — 持续观察音箱播放是否真的在推进
// 用法: node cast-poll.js [host] [秒数]
const { Client, DefaultMediaReceiver } = require('castv2-client');
const http = require('http');
const host = process.argv[2] || '192.168.5.246';
const secs = parseInt(process.argv[3] || '40', 10);

function served() {
  return new Promise((res) => {
    const rq = http.get('http://192.168.5.227:8080/health', { timeout: 4000 }, (r) => {
      let b = '';
      r.on('data', (d) => (b += d));
      r.on('end', () => {
        const m = /served=(\d+)/.exec(b);
        res(m ? parseInt(m[1], 10) : null);
      });
    });
    rq.on('error', () => res(null));
    rq.on('timeout', () => { rq.destroy(); res(null); });
  });
}

const c = new Client();
c.on('error', (e) => { console.error('client error:', e.message); process.exit(1); });

c.connect(host, () => {
  c.launch(DefaultMediaReceiver, () => {
    let prev = null, prevT = null, stalls = 0;
    const tick = () => {
      const st = { state: '-', ct: null, idle: '' };
      c.getStatus((err, s) => {
        if (!err && s) {
          st.state = s.playerState || '-';
          if (s.app && s.app.currentTime != null) st.ct = s.app.currentTime;
          else if (s.mediaSession && s.mediaSession.currentTime != null) st.ct = s.mediaSession.currentTime;
          if (s.idleReason) st.idle = ' idleReason=' + s.idleReason;
          if (s.playerState && s.playerState !== 'PLAYING' && s.playerState !== 'BUFFERING') {
            st.idle += ' ' + JSON.stringify(s).slice(0, 160);
          }
        } else if (err) st.state = '查询失败:' + err.message;
        served().then((sv) => {
          let note = '';
          if (prev !== null && sv !== null) {
            const d = sv - prev;
            note = ` servedΔ=${d} (${(d / 96000).toFixed(1)}s音频)`;
          }
          if (st.ct != null && prevT != null) {
            if (Math.abs(st.ct - prevT) < 0.5) { stalls++; note += ` ⚠ currentTime 没推进(${stalls}次)`; }
            else note += ` 推进 ${(st.ct - prevT).toFixed(1)}s`;
          }
          console.log(`  ${new Date().toLocaleTimeString()}  ${st.state}${st.idle}  currentTime=${st.ct === null ? '?' : st.ct.toFixed(1)}${note}`);
          prev = sv; prevT = st.ct;
        });
      });
    };
    tick();
    const iv = setInterval(() => {
      tick();
      if ((Date.now() - t0) / 1000 > secs) { clearInterval(iv); console.log(`  结束：stall 次数=${stalls}`); c.close(); process.exit(0); }
    }, 5000);
    const t0 = Date.now();
  });
});
