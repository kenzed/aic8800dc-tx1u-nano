#!/usr/bin/env node
// cast-keep.js — 音箱守护：不是 PLAYING 就重新拉起。
//
// 为什么需要：chunked WAV 在 Chromecast 眼里缓冲一旦耗干，它会停在 BUFFERING
// **自己不会恢复**（实测卡 BUFFERING currentTime=89.8s 连续 24 s 不动），必须有人看着。
//
// 为什么调用 cast-play.js 而不是自己 LOAD：cast-play 用的是原始 MediaController
// 接口 `ctrl.load({contentId…}, {autoplay:true}, cb)`。我自己用 DefaultMediaReceiver
// 的包装版时漏了 autoplay，结果 LOAD 回 IDLE、源端一个 SYN 都收不到，
// 看起来像"网络不通"，其实是少传一个参数——所以复用已验证的那条路径。
//
// 用法: node cast-keep.js <url> [contentType] [音箱IP] [检查间隔s] [LIVE|BUFFERED]
const { execFile } = require('child_process');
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
