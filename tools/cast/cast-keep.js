#!/usr/bin/env node
// cast-keep.js — 音箱守护：按**播放进度**判死活，卡死就重新 LOAD。
//
// 为什么需要：chunked 直播（现在是 MP3）在 Chromecast 眼里缓冲一旦耗干，它会停在
// BUFFERING **自己不会恢复**（实测卡 BUFFERING currentTime=89.8s 连续 24 s 不动），
// 必须有人看着。
//
// 为什么调用 cast-play.js 而不是自己 LOAD：cast-play 用的是原始 MediaController
// 接口 `ctrl.load({contentId…}, {autoplay:true}, cb)`。我自己用 DefaultMediaReceiver
// 的包装版时漏了 autoplay，结果 LOAD 回 IDLE、源端一个 SYN 都收不到，
// 看起来像"网络不通"，其实是少传一个参数——所以复用已验证的那条路径。
//
// 用法: node cast-keep.js [轮询秒] [http://…/fm.mp3] [audio/mpeg] [<音箱IP>]
//   参数**按内容形状识别**，顺序随意（按位置传参曾把间隔当 URL，酿成 LOAD 风暴）
const { execFile, execFileSync } = require('child_process');
const path = require('path');
const client = require('castv2-client');
const { DefaultMediaReceiver } = require('castv2-client');

// 参数解析按“内容形状”认，绝不按位置认。
// 为什么：以前写成 argv[2]=URL、argv[5]=间隔，而我习惯 `cast-keep.js 15` 传间隔，
// 于是 URL 变成了 "15"，守护每 10 秒 LOAD 一次空气，**它自己把会话摧毁**——
// 之前多次判定“音箱坏了”其实都是这类自残。位置参数是陷阱。
let URL_ = 'http://192.168.5.227:8080/fm.mp3';
let TYPE = 'audio/mpeg';
let SPK = '192.168.5.246';
let EVERY = 20;
let STYPE = 'LIVE';
for (const a of process.argv.slice(2)) {
  if (/^https?:\/\//.test(a)) URL_ = a;
  else if (/^audio\//.test(a)) TYPE = a;
  else if (/^(\d+\.){3}\d+$/.test(a)) SPK = a;
  else if (/^\d+$/.test(a)) EVERY = parseInt(a, 10);
  else if (/^(LIVE|BUFFERED)$/.test(a)) STYPE = a;
  else console.log(`  ⚠ 忽略无法识别的参数: ${a}`);
}
if (!/^https?:\/\//.test(URL_)) { console.error('URL 非法：' + URL_); process.exit(2); }
EVERY *= 1000;
const GRACE = 45000;      // 每次 LOAD 后的宽限期：刚 LOAD 完必然经 BUFFERING
const BAD_N = 3;          // 连续几次判定丌对才真重 LOAD（单次 Buffering/抖动忽略）

// —— 设备发现兜底 ——
// 为什么：本来只认一个硬编码 IP。音箱重启后只要 DHCP 换了地址，keeper 就会
// “看着在跑、其实全瞎”——历史上这类残留把我们的判断带到“硬件坏了”上去。
// 只在**连续连不上**时才查 mDNS，并且用网卡地址确认是同一台：
// 不能“局域网里随便一台 Chromecast”就往上 LOAD。SPK_MAC="" 可关掉这道校验。
const SPK_MAC = (process.env.SPK_MAC === undefined ? '30:fd:38:67:d3:52' : process.env.SPK_MAC).toLowerCase();
const MDNS = path.join(__dirname, 'mdns-cast.py');
const STATE = path.join(__dirname, 'spk.state');
const net = require('net');

function macOf(ip) {
  try {
    execFileSync('ping', ['-c', '1', '-W', '1', ip], { timeout: 3000 });
  } catch (e) { /* 不回 ICMP 也算，后面看邻居表 */ }
  try {
    // ⚠ 别写 ['ip','-neigh','show',ip]：本机 iproute2 6.19 会回
    // "Option -neigh is unknown"（对象简写不再接受），于是 macOf 静默返回 null，
    // MAC 校验把**正确的那台**也判掉，兜底就变成空转。用空格式，再拿 arp 兜底。
    const tries = [['ip', ['neigh', 'show', ip]], ['arp', ['-n', ip]]];
    for (const [cmd, args] of tries) {
      let out = '';
      try { out = execFileSync(cmd, args, { encoding: 'utf8', timeout: 4000 }); } catch (e) { continue; }
      const m = out.match(/((?:[0-9a-f]{2}:){5}[0-9a-f]{2})/i);
      if (m) return m[1].toLowerCase();
    }
    return null;
  } catch (e) { return null; }
}

// 本网络实测：**组播 mDNS 一个应答都拿不到**（mdns-cast.py 返回 rc=1，音箱醒着也一样；
// 典型原因是 AP 开了组播隔离 / IGMP snooping 没放行 5353）。而**扫 /24 的 TCP 8009
// 只要 2 s 就能定位**。所以两道都上：mDNS 快、8009 扇描可靠。
function probe8009(ip) {
  return new Promise((resolve) => {
    const s = net.connect({ host: ip, port: 8009 });
    const done = (v) => { s.destroy(); resolve(v); };
    s.setTimeout(600, () => done(false));
    s.once('connect', () => done(true));
    s.once('error', () => done(false));
  });
}

async function sweep8009(base) {
  const ips = [];
  for (let i = 1; i <= 254; i++) ips.push(`${base}.${i}`);
  const hits = [];
  for (let i = 0; i < ips.length; i += 64) {
    const chunk = ips.slice(i, i + 64);
    const res = await Promise.all(chunk.map(async ip => [ip, await probe8009(ip)]));
    for (const [ip, ok] of res) if (ok) hits.push(ip);
  }
  return hits;
}

async function discover() {
  const base = SPK.split('.').slice(0, 3).join('.');
  let out = '';
  try {
    out = execFileSync('python3', [MDNS], { encoding: 'utf8', timeout: 15000 });
  } catch (e) { out = ''; }
  let ips = [...new Set([...out.matchAll(/IP (\d+\.\d+\.\d+\.\d+)/g)].map(m => m[1]))];
  let how = 'mDNS';
  if (!ips.length) {
    ips = await sweep8009(base);
    how = '扫描 TCP 8009';
  }
  if (!ips.length) return { err: 'mDNS 无应答，扇描 8009 也没命中（音箱不在线或不在本 /24）' };
  for (const ip of ips) {
    const mac = macOf(ip);
    if (SPK_MAC && mac !== SPK_MAC) {
      console.log(`${t()} ${how} 发现候选 ${ip}，但 MAC=${mac || '未知'} 不是我们那台，忽略`);
      continue;
    }
    return { ip, mac, how };
  }
  return { err: `候选 ${ips.join(',')} 里没有 MAC=${SPK_MAC} 的设备` };
}
const PLAYER = path.join(__dirname, 'cast-play.js');
const t = () => new Date().toTimeString().slice(0, 8);

function status() {
  return new Promise((resolve) => {
    const c = new client.Client();
    const done = (v) => { try { c.close(); } catch (e) { } resolve(v); };
    c.on('error', () => done(null));
    const timer = setTimeout(() => done(null), 12000);
    c.connect(SPK, () => {
      c.launch(DefaultMediaReceiver, (err, session) => {
        if (err) { clearTimeout(timer); return done(null); }
        session.getStatus((e, s) => {
          clearTimeout(timer);
          done(s || null);
        });
      });
    });
  });
}

const restart = () => new Promise((resolve) => {
  execFile('node', [PLAYER, URL_, TYPE, SPK, STYPE], { timeout: 60000 },
    (err, out) => {
      const tail = (out || '').trim().split('\n').filter(Boolean).slice(-2).join(' | ');
      console.log(`${t()} 拉起: ${err ? '失败 ' + err.message : tail}`);
      resolve();
    });
});

(async () => {
  // 单实例锁：两个守护同时跑会互相打断——每次 LOAD 都会重置会话，
  // 听起来就是“刚连上又断”。实测踩过。
  const fs = require('fs');
  const PF = path.join(__dirname, 'cast-keep.pid');
  try {
    const old = parseInt(fs.readFileSync(PF, 'utf8').trim(), 10);
    if (old && old !== process.pid) {
      process.kill(old, 0);                       // 活着就抛
      console.log(`${t()} 已有守护在跑（pid ${old}），本次退出`);
      process.exit(0);
    }
  } catch (e) { /* 没文件或进程不在 → 继续 */ }
  fs.writeFileSync(PF, String(process.pid));
  let fails = 0;
  console.log(`${t()} cast-keep 启动 pid=${process.pid} → ${URL_} (${TYPE}) @${SPK} 每 ${EVERY / 1000}s 宽限 ${GRACE / 1000}s 阈值 ${BAD_N}`);
  let bad = 0;
  let lastLoad = 0;
  let nulls = 0, lastProbe = 0;
  let lastCT = null, lastAt = 0, stuck = 0;
  for (;;) {
    const s = await status();
    const st = s ? s.playerState : null;
    const ct = s ? (s.currentTime || 0) : null;
    const now = Date.now();
    // 判据是**进度**，不是状态名。
    //   只看状态名的两个错都踩过：把 BUFFERING 当错 → LOAD 风暴；
    //   把 BUFFERING 当对 → 冻住的 BUFFERING 没人救（实测凌晨冻在 225.3 s）。
    //   唯一可信的是 currentTime 在不在涨。
    const advanced = (ct != null && lastCT != null) ? ct - lastCT : null;
    const dt = lastAt ? (now - lastAt) / 1000 : 0;
    lastCT = ct; lastAt = now;

    const alive = (st === 'PLAYING' || st === 'BUFFERING');
    // 音箱重启 / 换了 DHCP 地址：连着两轮无响应就去 mDNS 重新找一次
    if (st === null) nulls++; else nulls = 0;
    if (nulls >= 2 && now - lastProbe > 60000) {
      lastProbe = now;
      const d = await discover();
      if (d.err) {
        console.log(`${t()} 发现兜底：${d.err}`);
      } else if (d.ip !== SPK) {
        console.log(`${t()} ⚠ 音箱地址变了 ${SPK} → ${d.ip}（MAC ${d.mac || '?'}，经 ${d.how}），切过去`);
        SPK = d.ip;
        try { fs.writeFileSync(STATE, `${d.ip}\t${d.mac || '?'}\t${new Date().toISOString()}\n`); } catch (e) { }
      } else {
        console.log(`${t()} 发现兜底（${d.how}）：确认还是 ${SPK}，它只是暂时不可达（重启中？）`);
      }
    }
    // 两轮都没涨过 5 s 就算卡住（正常播放一轮应≈间隔秒数）
    if (alive && advanced != null && advanced < 5) stuck++; else if (alive) stuck = 0;

    if (alive && stuck < 2) {
      if (bad) console.log(`${t()}   已恢复（${st}）`);
      bad = 0; fails = 0;
      console.log(`${t()} ${st} t=${ct.toFixed(0)}s` +
        (advanced != null ? ` (+${advanced.toFixed(1)}s/${dt.toFixed(0)}s)` : '') +
        (stuck ? ` 卡住计数 ${stuck}` : ''));
      await new Promise(r => setTimeout(r, EVERY));
      continue;
    }

    bad++;
    const inGrace = now - lastLoad < GRACE;
    if (bad < BAD_N || inGrace) {
      console.log(`${t()} ${st || '无响应'} t=${ct == null ? '?' : ct.toFixed(0)} 卡住=${stuck}（第 ${bad} 次${inGrace ? '，LOAD 宽限中' : ''}，先不动）`);
    } else {
      console.log(`${t()} 判定死亡（${st || '无响应'} / 卡住 ${stuck} 轮），重新 LOAD`);
      await restart();
      lastLoad = now; bad = 0; stuck = 0; lastCT = null;
      if (++fails >= 5) {
        console.log(`${t()} 连续 5 次拉起失败，退出（查 SDR / 供电 / 音箱）`);
        process.exit(1);
      }
    }
    await new Promise(r => setTimeout(r, EVERY));
  }
})();
