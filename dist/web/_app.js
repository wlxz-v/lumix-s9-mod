"use strict";
/* LUMIX DC-S9 FW 0210 - bilingual archive activator runtime (schema 11).
   Transport: WebSerial + WebUSB CDC + Android native serial bridge.
   All write plans are emitted from 已过实拍/ archive JSON by tools/webgen/_emit_payload.py. */
/* ------------------------------------------------------------ inflate --- */
var INFLATE = (function(){
  var LBASE = [3,4,5,6,7,8,9,10,11,13,15,17,19,23,27,31,35,43,51,59,67,83,99,115,131,163,195,227,258];
  var LEXT  = [0,0,0,0,0,0,0,0,1,1,1,1,2,2,2,2,3,3,3,3,4,4,4,4,5,5,5,5,0];
  var DBASE = [1,2,3,4,5,7,9,13,17,25,33,49,65,97,129,193,257,385,513,769,1025,1537,2049,3073,
               4097,6145,8193,12289,16385,24577];
  var DEXT  = [0,0,0,0,1,1,2,2,3,3,4,4,5,5,6,6,7,7,8,8,9,9,10,10,11,11,12,12,13,13];
  var CLORDER = [16,17,18,0,8,7,9,6,10,5,11,4,12,3,13,2,14,1,15];

  function makeTree(lens){
    var counts = [], dec = [], next = [], i, L, left = 1, code = 0;
    for (i = 0; i < 16; i++){ counts.push(0); dec.push({}); next.push(0); }
    for (i = 0; i < lens.length; i++) counts[lens[i]]++;
    counts[0] = 0;
    for (i = 1; i < 16; i++){ left = (left << 1) - counts[i]; if (left < 0) return null; }
    for (i = 1; i < 16; i++){ next[i] = code; code = (code + counts[i]) << 1; }
    for (i = 0; i < lens.length; i++){ L = lens[i]; if (L) dec[L][next[L]++] = i; }
    return dec;
  }

  function inflate(data){
    var pos = 0, bitbuf = 0, bitcnt = 0;
    var out = new Uint8Array(Math.max(1024, data.length * 6)), outLen = 0;

    function need(n){
      while (bitcnt < n){
        if (pos >= data.length) throw new Error("载荷截断");
        bitbuf |= data[pos++] << bitcnt;
        bitcnt += 8;
      }
    }
    function bits(n){
      if (n === 0) return 0;
      need(n);
      var v = bitbuf & ((1 << n) - 1);
      bitbuf >>>= n; bitcnt -= n;
      return v;
    }
    function put(b){
      if (outLen === out.length){
        var g = new Uint8Array(out.length * 2); g.set(out); out = g;
      }
      out[outLen++] = b;
    }
    function sym(t){
      var acc = 0, len, hit;
      for (len = 1; len < 16; len++){
        acc = (acc << 1) | bits(1);
        hit = t[len][acc];
        if (hit !== undefined) return hit;
      }
      throw new Error("Huffman 码表损坏");
    }
    function block(lt, dt){
      for (;;){
        var s = sym(lt);
        if (s < 256) put(s);
        else if (s === 256) return;
        else {
          s -= 257;
          if (s >= 29) throw new Error("长度符号越界");
          var len = LBASE[s] + bits(LEXT[s]);
          var ds = sym(dt);
          if (ds >= 30) throw new Error("距离符号越界");
          var dist = DBASE[ds] + bits(DEXT[ds]);
          if (dist > outLen) throw new Error("回溯距离越界");
          var start = outLen - dist, i;
          for (i = 0; i < len; i++) put(out[start + i]);
        }
      }
    }

    var fixedL = null, fixedD = null, i, k;
    for (;;){
      var last = bits(1), type = bits(2);
      if (type === 0){
        bitbuf = 0; bitcnt = 0;
        if (pos + 4 > data.length) throw new Error("stored 块截断");
        var n = data[pos] | (data[pos + 1] << 8);
        pos += 4;
        if (pos + n > data.length) throw new Error("stored 数据截断");
        for (i = 0; i < n; i++) put(data[pos++]);
      } else if (type === 1){
        if (!fixedL){
          var l = [], d = [];
          for (i = 0; i < 288; i++) l.push(i < 144 ? 8 : i < 256 ? 9 : i < 280 ? 7 : 8);
          for (i = 0; i < 30; i++) d.push(5);
          fixedL = makeTree(l); fixedD = makeTree(d);
        }
        block(fixedL, fixedD);
      } else if (type === 2){
        var hlit = bits(5) + 257, hdist = bits(5) + 1, hclen = bits(4) + 4;
        var cl = [];
        for (k = 0; k < 19; k++) cl.push(0);
        for (k = 0; k < hclen; k++) cl[CLORDER[k]] = bits(3);
        var ct = makeTree(cl);
        if (!ct) throw new Error("码长表损坏");
        var lens = [], total = hlit + hdist;
        while (lens.length < total){
          var s2 = sym(ct), rep, m;
          if (s2 < 16){ lens.push(s2); continue; }
          if (s2 === 16){
            if (!lens.length) throw new Error("重复码缺少前值");
            rep = 3 + bits(2);
            var prev = lens[lens.length - 1];
            if (lens.length + rep > total) throw new Error("码长重复溢出");
            for (m = 0; m < rep; m++) lens.push(prev);
          } else if (s2 === 17){
            rep = 3 + bits(3);
            if (lens.length + rep > total) throw new Error("码长重复溢出");
            for (m = 0; m < rep; m++) lens.push(0);
          } else {
            rep = 11 + bits(7);
            if (lens.length + rep > total) throw new Error("码长重复溢出");
            for (m = 0; m < rep; m++) lens.push(0);
          }
        }
        var lt = makeTree(lens.slice(0, hlit)), dt = makeTree(lens.slice(hlit));
        if (!lt || !dt) throw new Error("字面量/距离码表损坏");
        block(lt, dt);
      } else throw new Error("块类型非法");
      if (last) break;
    }
    return out.subarray(0, outLen);
  }
  return { inflate: inflate };
})();

/* ------------------------------------------------------------- payload --- */
var HIGH = 0x100000000;   /* 固件 VA 全部在 4 GiB 以上，载荷只存低 32 位 */
var S9 = null;

function b64ToBytes(b64){
  var bin = atob(b64), n = bin.length, u = new Uint8Array(n), i;
  for (i = 0; i < n; i++) u[i] = bin.charCodeAt(i);
  return u;
}
function vaOf(lo){ return lo + HIGH; }
function hiOf(a){ return Math.floor(a / 4294967296); }
function loOf(a){ return a % 4294967296; }
function hex8(n){ var s = n.toString(16); while (s.length < 8) s = "0" + s; return s; }
function hex16(a){ return hex8(hiOf(a)) + hex8(loOf(a)); }
function hex9(a){ return a.toString(16); }

/* Write-window guard: every op must lie whole inside a firmware partition or the
   scratch RAM range, and must never touch EEPROM. Mirrors tools/mls9txt.py. */
function rangeOk(va, size){
  if (!S9 || !S9.ranges) return "payload not loaded";
  var ee = S9.ee || [], i, r;
  if (ee.length === 2 && va >= vaOf(ee[0]) && va <= vaOf(ee[1])) return T("precheckFail") + " EEPROM";
  for (i = 0; i < S9.ranges.length; i++){
    r = S9.ranges[i];
    if (va >= vaOf(r[0]) && va + size - 1 <= vaOf(r[1])) return "";
  }
  return T("precheckFail") + " out of range";
}


/* ------------------------------------------------------------ logging --- */
var log = (function(){
  var box = null;
  function t(){ return new Date().toTimeString().slice(0, 8); }
  function add(cls, s){
    if (!box) return;
    var d = document.createElement("div");
    d.className = "log-line " + cls;
    d.innerHTML = '<span class="ts">' + t() + '</span>' + String(s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    box.appendChild(d);
    box.scrollTop = box.scrollHeight;
  }
  return {
    bind: function(e){ box = e; },
    add:  add,
    info: function(s){ add("i", s); },
    ok:   function(s){ add("s", s); },
    err:  function(s){ add("e", s); },
    warn: function(s){ add("w", s); },
    plain:function(s){ add("", s); }
  };
})();

function say(id, cls, html){
  var e = document.getElementById(id);
  if (!e) return;
  if (!html){ e.innerHTML = ""; return; }
  e.innerHTML = '<div class="alert ' + cls + '">' + html + '</div>';
}

/* ===== TRANSPORT: WebSerial 优先，缺失时退到 WebUSB CDC-ACM（安卓） =====
   两种通路对上层暴露同一个接口：open() / write(str) / close() / onData(cb)。
   CDC-ACM 走 04DA:2370 的 FF/A0/B0 接口上的 bulk 端点 —— 前提是第 1 步已经用
   WebUSB 把这个设备 claim 住了（同源同会话，句柄可复用）。 */
var TRANSPORT = null, TRX_HOOK = null;
var CDC_TX_EP = null, CDC_RX_EP = null;

/* 找一对 bulk 端点当 CDC 数据通路。
   第一轮只认 FF/A0/B0（服务模式下厂商接口自带的 bulk 对）；
   找不到就退化成「任意带一进一出 bulk 的 alternate」——真·CDC 串口模式
   04DA:FFFE 走的是 CDC-DATA 接口（class 0x0A），原实现只认 FF/A0/B0
   会直接报「没有可用的 CDC bulk 端点」。 */
function cdcFindEps(dev){
  CDC_TX_EP = null; CDC_RX_EP = null;
  var ifs = dev.configuration.interfaces, i, j, k, alt, eps, ep;
  function scan(matchAlt){
    for (i = 0; i < ifs.length; i++)
      for (j = 0; j < ifs[i].alternates.length; j++){
        alt = ifs[i].alternates[j];
        if (!matchAlt(alt)) continue;
        eps = alt.endpoints || [];
        for (k = 0; k < eps.length; k++){
          ep = eps[k];
          if (ep.type !== "bulk") continue;
          if (ep.direction === "out" && CDC_TX_EP === null) CDC_TX_EP = ep.endpointNumber;
          if (ep.direction === "in"  && CDC_RX_EP === null) CDC_RX_EP = ep.endpointNumber;
        }
      }
  }
  scan(function(a){ return a.interfaceClass === 0xFF && a.interfaceSubclass === 0xA0 && a.interfaceProtocol === 0xB0; });
  if (CDC_TX_EP === null || CDC_RX_EP === null){
    CDC_TX_EP = null; CDC_RX_EP = null;
    scan(function(a){ return a.endpoints && a.endpoints.length > 0; });
  }
  return CDC_TX_EP !== null && CDC_RX_EP !== null;
}

/* 安卓原生桥（让 navigator.serial 由 Android 层的 USB 驱动替身实现；
   assets/native_serial.js 装上的桥就是这个对象）。
   页面这边不再碰 navigator.usb —— 安卓 Chrome 的 WebUSB 授权要 oauth，
   每次插拔都要重新弹一次，实测走不通。 */
function nativeSerialAvailable(){
  return typeof window !== "undefined" && !!window.NativeUsb && !!window.navigator.serial && !!navigator.serial.__androidBridge;
}

function makeNativeSerialTransport(){
  var polling = false;
  return {
    name: "native-serial",
    async open(){
      /* serialPick 打开的是原生端口对象，这里只要确认真的连上了。 */
      var p = await serialPick();
      polling = true;
      log.ok("安卓原生串口通路已打开（USB host 直连）");
      (async function(){
        while (polling && port && port.pollText){
          try {
            var chunk = await port.pollText(900);
            if (chunk) feedRx(chunk);
          } catch (e){
            if (!polling) break;
            log.warn("原生串口读取：" + e.message);
            await sleep(300);
          }
        }
      })();
      /* 已经打开的 port 就是 TRANSPORT 的端口，页面别再用 port.readable 那条路 */
      return this;
    },
    async write(str){ await swrite(str); },
    async close(){ polling = false; }
  };
}

function makeUsbCdcTransport(){
  var polling = false, dec = new TextDecoder();
  return {
    name: "usb-cdc",
    async open(){
      /* 优先复用第 1 步已打开的服务模式句柄；相机已经在真·CDC 模式时，
         usbOpen 会抛带 cdcDevice 的错，这里退回去用那个句柄。 */
      var dev = null;
      try { dev = await usbOpen(); }
      catch (e){
        if (e && e.cdcDevice) dev = e.cdcDevice;
        else throw e;
      }
      if (!cdcFindEps(dev)) throw new Error("该设备没有可用的 CDC bulk 端点");
      var ifNum = dev.configuration.interfaces.find(function(f){
        return f.alternates.some(function(a){ return a.interfaceClass === 0xFF; });
      });
      ifNum = ifNum ? ifNum.interfaceNumber : 0;
      try { await dev.claimInterface(ifNum); } catch (e){ /* 第 1 步已 claim，忽略 */ }
      polling = true;
      TRX_HOOK = feedRx;
      (async function(){
        while (polling){
          try {
            var r = await dev.transferIn(CDC_RX_EP, 4096);
            if (r && r.data && r.data.byteLength){
              var s = dec.decode(new Uint8Array(r.data.buffer, r.data.byteOffset, r.data.byteLength), {stream:true});
              if (s && TRX_HOOK) TRX_HOOK(s);
            }
          } catch (e){
            if (!polling) break;
            await sleep(50);
          }
        }
      })();
      log.ok("USB CDC-ACM 通路已打开（WebUSB）");
      return this;
    },
    async write(str){
      var dev = await usbOpen();
      var buf = new TextEncoder().encode(str);
      for (var off = 0; off < buf.length; off += 64)
        await dev.transferOut(CDC_TX_EP, buf.slice(off, off + 64));
    },
    async close(){ polling = false; TRX_HOOK = null; }
  };
}

function makeSerialTransport(){
  return {
    name: "webserial",
    async open(){ await serialPick(); return this; },
    async write(str){ await swrite(str); },
    async close(){ await serialClose(); }
  };
}

async function transportOpen(){
  if (TRANSPORT) return TRANSPORT;
  if (nativeSerialAvailable()){
    TRANSPORT = makeNativeSerialTransport();
    await TRANSPORT.open();
    return TRANSPORT;
  }
  if (serialSupported()){
    TRANSPORT = makeSerialTransport();
    try { await TRANSPORT.open(); } catch (e){
      TRANSPORT = null;
      if (!usbSupported()) throw e;
      log.warn("WebSerial 不可用（" + e.message + "），改用 USB CDC-ACM 通路");
      TRANSPORT = makeUsbCdcTransport();
      await TRANSPORT.open();
    }
    return TRANSPORT;
  }
  if (usbSupported()){
    TRANSPORT = makeUsbCdcTransport();
    await TRANSPORT.open();
    return TRANSPORT;
  }
  throw new Error("这个浏览器既没有 WebSerial 也没有 WebUSB");
}

async function transportWrite(str){ var t = await transportOpen(); return t.write(str); }
async function transportClose(){ if (TRANSPORT){ await TRANSPORT.close(); TRANSPORT = null; } }

/* ------------------------------------------------------------- serial --- */
var port = null, reader = null, readerTask = null, rx = "";

/* 原生桥可能以三种形态出现，必须全认：
     1) navigator.serial.__androidBridge  —— defineProperty 装成功
     2) navigator.serial 是 WebView 自带的（没有 __androidBridge）而我们退到了 __serialFallback
     3) window.__s9SerialShim 为真        —— 脚本自己打的成功标记
   只认第 1 种会在部分机型上误判"无串口能力"，把用户赶去桌面版，而其实桥是好的。 */
function nativeSerialInstalled(){
  if (typeof window === "undefined") return false;
  try {
    if (window.__s9SerialShim === true) return true;
    if (window.__serialFallback && window.__serialFallback.__androidBridge) return true;
    if (window.navigator && window.navigator.serial &&
        window.navigator.serial.__androidBridge) return true;
  } catch (e) {}
  return false;
}

/** 真正可用的 serial 对象：优先 navigator.serial，其次 window.__serialFallback。 */
function serialObj(){
  try {
    if (window.navigator && window.navigator.serial) return window.navigator.serial;
  } catch (e) {}
  return window.__serialFallback || null;
}

function serialSupported(){
  if (typeof window === "undefined") return false;
  if (nativeSerialInstalled()) return true;   /* app 内不需要 isSecureContext */
  if (!serialObj()) return false;
  return !!window.isSecureContext;
}
function usbSupported(){
  return typeof navigator !== "undefined" && !!navigator.usb && window.isSecureContext;
}

async function serialPick(){
  if (!serialSupported()) throw new Error("当前环境不支持 WebSerial（需要桌面版 Chrome / Edge，或安卓 Chrome + localhost / HTTPS）");
  if (port && port.readable) return port;
  var so = serialObj();
  if (!so) throw new Error("没有可用的串口对象（原生桥未装好）");
  var ports = await so.getPorts();
  /* 只自动复用 04DA（Panasonic）相机串口，避免之前误选了蓝牙/系统串口后一直静默连错 */
  var camPort = null;
  for (var k = 0; k < ports.length; k++){
    var pinfo = ports[k].getInfo ? ports[k].getInfo() : null;
    if (pinfo && (pinfo.usbVendorId === USB_VID || pinfo.usbProductId === USB_PID_CDC)){ camPort = ports[k]; break; }
  }
  if (!camPort){
    var so2 = serialObj();
    if (!so2 || typeof so2.requestPort !== "function")
      throw new Error("没有可选的串口。相机是否已插上、是否在服务模式 / 串口模式、OTG 是否打开？");
    port = await so2.requestPort({ filters: [{ usbVendorId: USB_VID }] });
  } else {
    port = camPort;
  }
  try {
    var ci = port.getInfo ? port.getInfo() : null;
    if (ci && ci.usbVendorId) log.info("选中串口 VID:PID=" + ci.usbVendorId.toString(16).toUpperCase() + ":" + (ci.usbProductId || 0).toString(16).toUpperCase());
  } catch (e){}
  if (port && port.__androidNative){
    /* 原生端口：open 由 Java 侧做 CDC 初始化（SET_LINE_CODING 115200 8N1 +
       SET_CONTROL_LINE_STATE DTR/RTS），页面只管发起。
       失败时 Java 会抛 "no session" / "dp0" / "permission denied" 这类内部字样，
       对用户毫无意义——这里翻译成能照做的三句话。 */
    try {
      await port.open({ baudRate: 115200 });
    } catch (e){
      var msg = String(e && e.message ? e.message : e);
      var hint;
      if (/no session|dp\d|session/i.test(msg))
        hint = "相机被独占或已掉线（安卓侧报 no session）。请：\n"
             + "① 拔插一次 USB-C 线；② 确认相机屏幕没黑、没进休眠；\n"
             + "③ 确认没有别的 App（相机助手 / 图传 / 文件管理器）在占用它；\n"
             + "④ 若相机在 U 盘模式，先按第 1 步切成串口模式。";
      else if (/permission|denied/i.test(msg))
        hint = "USB 权限还没给。重新插线，等系统弹「允许访问 USB 设备」时点允许。";
      else if (/no device|not found|empty/i.test(msg))
        hint = "没有枚举到相机。确认 OTG 打开、用的是数据线（不是纯充电线）、"
             + "相机在服务模式屏幕显示供电提示。";
      else
        hint = "原生串口打不开：" + msg;
      throw new Error(hint + "\n（原始错误: " + msg + "）");
    }
    log.ok("原生串口已打开 @115200 8N1（DTR/RTS 由 Android 侧置位）");
    return port;
  }
  if (port && port.__androidPort){ await port.open({ baudRate: 115200 }); return port; }
  await port.open({ baudRate: 115200, dataBits: 8, stopBits: 1, parity: "none", flowControl: "none", bufferSize: 4096 });
  log.ok("串口已打开 @115200 8N1");
  /* 必须显式拉 DTR + RTS：命令行工具（tools/mlconsole.py:104）的 DCB 就是
     fDtrControl = fRtsControl = 1。WebSerial 默认不置这两根线，相机侧可能
     因此一直不发送任何字节 —— 这正是「写入静默、读回全无」的物理原因。 */
  try {
    await port.setSignals({ dataTerminalReady: true, requestToSend: true });
    log.ok("DTR/RTS 已拉高");
  } catch (e){ log.warn("无法设置 DTR/RTS（" + e.message + "），若相机无回传请换桌面版浏览器"); }
  serialStartReader();
  return port;
}

function serialStartReader(){
  if (port && port.__androidNative) return; /* 原生端口由 native transport 的后台 poll 收包 */
  if (!port || !port.readable || readerTask) return;
  reader = port.readable.getReader();
  rx = ""; rxDropped = 0;
  readerTask = (async function(){
    var dec = new TextDecoder();
    try {
      for (;;){
        var r = await reader.read();
        if (r.done) break;
        if (r.value){
          feedRx(dec.decode(r.value, { stream: true }));
        }
      }
    } catch (e){ log.err("串口读取出错：" + e.message); }
    finally { readerTask = null; }
  })();
}

async function serialStopReader(){
  if (reader){
    try { await reader.cancel(); } catch (e){}
    try { reader.releaseLock(); } catch (e){}
    reader = null;
  }
  readerTask = null;
}

async function serialClose(){
  await serialStopReader();
  if (port){
    try { await port.close(); } catch (e){}
    port = null;
  }
  TRANSPORT = null;
  setSerialBadge(false);
}

/* 闸门自检：把三个输入（链路 / 机型 / 方案选中）的真实值摊开。
   按钮为什么是灰的，不再需要翻控制台猜。 */
function gateReport(){
  var link = false, linkWhy = "", model = "", selPlan = "";
  try { link = linkReady(); } catch (e){ linkWhy = e.message; }
  if (!link){
    if (typeof TRANSPORT === "undefined" || !TRANSPORT){
      linkWhy = "TRANSPORT 为空：还没点「连接相机串口」";
    } else {
      linkWhy = "TRANSPORT=" + TRANSPORT.name + "，但 linkReady() 判定为未连接";
    }
  }
  try { model = window.__camModel || sessionStorage.getItem("camModel") || ""; } catch (e){}
  try { var p = selectedPlan(); selPlan = p ? p.label : ""; } catch (e){}
  return {
    link: link, linkWhy: linkWhy,
    model: model, modelOk: isTargetModel(model),
    plan: selPlan,
    transport: (typeof TRANSPORT !== "undefined" && TRANSPORT) ? TRANSPORT.name : "-",
    portWritable: !!(typeof port !== "undefined" && port && port.writable),
    nativeSerial: nativeSerialAvailable(),
    usb: usbSupported(),
    serial: serialSupported()
  };
}

function renderGate(){
  var el = document.getElementById("gateBox");
  if (!el) return;
  var g = gateReport();
  var rows = [
    ["串口链路 linkReady()", g.link ? "OK" : "未连接", g.link ? "ok" : "err"],
    ["底层通路 TRANSPORT", g.transport, g.link ? "ok" : "dim"],
    ["port.writable", g.portWritable ? "有" : "无", g.portWritable ? "ok" : "dim"],
    ["机型 __camModel", g.model || "(空)", g.modelOk ? "ok" : "err"],
    ["所选方案", g.plan || "(未选)", g.plan ? "ok" : "err"],
    ["渲染后端", (window.__rendererInfo && window.__rendererInfo.provider)
        ? String(window.__rendererInfo.provider).split(" ")[0] : "未知",
     (window.__rendererInfo && window.__rendererInfo.provider
        && String(window.__rendererInfo.provider).indexOf("null") === 0) ? "err" : "ok"],
    ["navigator.usb", g.usb ? "支持" : "不支持", g.usb ? "ok" : "dim"],
    ["navigator.serial", g.serial ? "支持" : "不支持", g.serial ? "ok" : "dim"]
  ];
  var html = '<table class="gate-tbl">';
  for (var i = 0; i < rows.length; i++){
    html += '<tr><td>' + rows[i][0] + '</td><td class="g-' + rows[i][2] + '">' + rows[i][1] + '</td></tr>';
  }
  html += '</table>';
  if (!g.link && g.linkWhy) html += '<div class="g-err">' + g.linkWhy + '</div>';
  if (g.link && !g.modelOk) html += '<div class="g-err">' + modelGateReason() + '</div>';
  el.innerHTML = html;
}

function refreshInstallButtons(){
  var on = linkReady();
  ["btnInstallPlan", "btnOneMode"].forEach(function(id){
    var e = document.getElementById(id);
    if (e) e.disabled = !(on && modelVerified());
  });
  var bI = document.getElementById("btnMultiInstall");
  if (bI){
    var n = 0;
    try { if (typeof updateMulti === "function") n = (updateMulti() || {}).names ? updateMulti().names.length : 0; } catch (e){}
    bI.disabled = !(on && modelVerified() && n > 0);
  }
  try { renderGate(); } catch (e){}
  /* 机型未过闸门时，始终给一个可点的出口 —— 不能只在某一次连接里出现，
     否则提示被后续 say() 覆盖后用户就失去入口了。 */
  try { ensureModelButton(); } catch (e){}
}

function ensureModelButton(){
  if (modelVerified()) return;
  if (document.getElementById("btnModelViaSerial")) return;
  var box = document.getElementById("serialMsg");
  if (!box) return;
  var b = document.createElement("button");
  b.id = "btnModelViaSerial";
  b.className = "blue";
  b.textContent = "从串口读取机型";
  b.style.marginTop = "8px";
  b.onclick = async function(){
    b.disabled = true; b.textContent = "正在问…";
    var m = await probeModelViaSerial();
    if (m){
      window.__camModel = m;
      try { sessionStorage.setItem("camModel", m); } catch (e){}
      refreshInstallButtons();
      say("serialMsg", "ok", "从串口读到机型 <b>" + m + "</b>，校验通过，安装按钮已放行。");
    } else {
      b.disabled = false; b.textContent = "从串口读取机型";
      say("serialMsg", "err", "串口没有回型号（ver / version / model 三条都试过了）。请把下方日志里这几次的原始回包发给我。");
    }
  };
  box.appendChild(b);
}
function setSerialBadge(on){
  var b = document.getElementById("serialBadge");
  if (!b) return;
  b.className = "badge" + (on ? " ok" : "");
  b.textContent = on ? "已连接" : "未连接";
  document.getElementById("btnSerialConnect").disabled = on;
  document.getElementById("btnSerialDisconnect").disabled = !on;
  /* 安装/下发类按钮统一走 refreshInstallButtons()，不要再在这里复制一份判断 */
  refreshInstallButtons();
  /* 只读/选择类按钮：串口连上即可用 */
  ["btnVerify", "btnMultiAll", "btnMultiNone"].forEach(function(id){
    var e = document.getElementById(id);
    if (e) e.disabled = !on;
  });
}

/* 统一收包口：串口 reader 与 USB-CDC 轮询都从这里进 rx
   rxDropped 记录缓冲被裁掉的字符数，使 rxAbs() 成为单调递增的绝对读位置——
   否则一旦 trim 把等待基线裁掉，"从头扫"会扫到上一轮遗留的 END 造成假阳性。 */
var rxDropped = 0;
function rxAbs(){ return rxDropped + rx.length; }
function feedRx(s){
  if (!s) return;
  rx += s;
  if (rx.length > 300000){
    var cut = rx.length - 150000;
    rx = rx.slice(cut);
    rxDropped += cut;
  }
  if (dataHook) dataHook(s);
}

async function swrite(s){
  /* 稳定路径：只要 WebSerial 的 port 在，就走和以前一模一样的写口。
     桌面 Chrome/Edge、macOS、Linux 全在这条路上，行为一字未改。 */
  if (port && port.writable){
    var w = port.writable.getWriter();
    try { await w.write(new TextEncoder().encode(s)); }
    finally { w.releaseLock(); }
    return;
  }
  /* 兜底：只有没有 WebSerial（安卓 Chrome）时才会到这里 —— 复用第 1 步
     已经 claim 住的 04DA:2370 FF/A0/B0 bulk 端点。桌面永远走不到。 */
  if (TRANSPORT && (TRANSPORT.name === "usb-cdc" || TRANSPORT.name === "native-serial")) return TRANSPORT.write(s);
  throw new Error("串口未打开");
}

function sleep(ms){ return new Promise(function(r){ setTimeout(r, ms); }); }

/* 等相机回显匹配；返回 match 或 null
   from 用 rxAbs() 的绝对读位置。基线若已被 trim 裁掉，只从现在往后扫，
   绝不回退到 0 —— 回退会把上一轮遗留的 END 当成本轮结果。 */
async function waitRx(re, timeoutMs, from){
  var t0 = Date.now();
  var start = (from === undefined ? rxAbs() : from);
  while (Date.now() - t0 < timeoutMs){
    var off = start - rxDropped;
    if (off < 0) off = 0;
    var tail = rx.slice(off);
    var m = tail.match(re);
    if (m) return m;
    await sleep(60);
  }
  return null;
}

var dataHook = null;

/* ---------------------------------------------------------------- WebUSB --- */
var USB_VID = 0x04DA, USB_PID = 0x2370;
/* 04DA:2370 = 服务模式（FF/A0/B0 厂商接口，能读写 RAM/EEPROM）
   04DA:FFFE = CDC-ACM 串口模式（相机已进串口，只有一个数据接口，没有厂商接口）
   第 1 步「只读校验」在两种模式下都应该能认到设备；只是串口模式下
   没有 FF/A0/B0，读不到型号/寄存器，所以只做「识别 + 提示」，不假装校验成功。 */
var USB_PID_CDC = 0xFFFE;

/* 机型闸门：唯一真机机型码。第 1 步只读校验成功后写入 sessionStorage，
   第 2/3 步 runPack 下发前必须与它一致，避免机型不符时盲写 RAM。 */
var EXPECTED_MODEL = "DSCD641";
/* 同一台相机的两种合法身份：
   DSCD641 —— 服务模式 CMD 0x02 读到的固件型号码；
   DC-S9   —— 串口 ver/version/model 回包里的 Modelname。
   凡是"是不是这台机器"的判断，一律走 isTargetModel()，不要各处硬比。 */
var MODEL_ALIASES = ["DSCD641", "DC-S9"];

function isTargetModel(m){
  try {
    var n = String(m || "").toUpperCase().replace(/\s+/g, "");
    return MODEL_ALIASES.indexOf(n) >= 0;
  } catch (e){ return false; }
}

/* 是否已通过第 1 步机型只读校验（读到机型 === EXPECTED_MODEL）。
   UI 层的安装按钮据此禁用；runPack 里还有一道同样的硬闸门作为兜底。 */
/* 机型有两种真身：服务模式 CMD 0x02 的 "DSCD641"，和串口命令给出的 "DC-S9"。
   两者都指同一台机器，谁先读到用谁。 */
function modelVerified(){
  try {
    var m = (window.__camModel || sessionStorage.getItem("camModel") || "").toUpperCase().replace(/\s+/g, "");
    return isTargetModel(m);
  } catch (e){ return false; }
}

/* 机型闸门没通过时的可读原因 + 自动补救。
   安卓上第 2/3 步走原生 USB host 串口，用户常常直接「连接相机串口」而跳过
   第 1 步，于是 camModel 永远是空、安装按钮永远是灰的 —— 那看起来像 bug，
   实际是没做只读校验。这里在串口连上时自动补一次只读探测。 */
/* 串口模式下相机以 04DA:FFFE 出现在系统里，04DA:2370（服务模式）那一刻已经不存在。
   WebUSB 拿不到设备，就永远读不到机型 —— 闸门于是一直锁死。所以串口模式下
   允许用「一次真实读回」当等价凭据：相机确实在回话、而且型号串对得上，就等于
   机型校验通过。它不是猜，是通过 115200 那条真链路把型号问出来的。 */
var MODEL_CMD_CONTESTED = false;

async function probeModelViaSerial(){
  if (!linkReady()) return null;
  /* mlconsole.py 实测可用的三条身份命令，依次试；哪条回 Modelname 就用哪条 */
  var CMDS = ["ver", "version", "model"];
  for (var ci = 0; ci < CMDS.length; ci++){
    var base = rxAbs();
    try { await swrite(CMDS[ci] + "\r"); } catch (e){ return null; }
    var t0 = Date.now(), buf = "";
    while (Date.now() - t0 < 1800){
      await sleep(120);
      buf = rx.slice(Math.max(0, base - rxDropped));
      /* 服务模式 CMD 0x02 给 "DSCD641"，串口命令给 "Modelname: DC-S9"，两种都认 */
      var m = buf.match(/DSC[0-9A-Z]{4,6}/);
      var v = buf.match(/Version\s*[:=]\s*([0-9A-Za-z]+)/i);
      if (v){ window.__camVersion = v[1]; }
      if (m){ window.__camModelRaw = m[0]; log.ok("串口 " + CMDS[ci] + " → " + m[0]); return m[0]; }
      var m2 = buf.match(/Modelname\s*[:=]\s*(DC-[A-Z0-9]+)/i);
      if (m2){ window.__camModelRaw = m2[1]; log.ok("串口 " + CMDS[ci] + " → " + m2[1]); return m2[1]; }
      if (buf.length > 600) break;
    }
    log.info("串口 " + CMDS[ci] + " 无型号回包，试下一条");
  }
  return null;
}

/* 真正的机型闸门：先看缓存，其次试着从串口问一次 */
async function ensureModelVerified(force){
  if (modelVerified() && !force) return true;
  /* 通路一：WebUSB 服务模式 04DA:2370 的 CMD 0x02（最权威，读的是固件里的型号串） */
  try {
    var st = await usbProbe();
    renderUsbGrid(st);
    log.ok("只读校验通过：model=" + st.model);
    return modelVerified();
  } catch (e){
    var msg = (e && e.message) || "";
    if (e && e.cdcDevice) msg = "相机已在串口模式（04DA:FFFE），没有厂商接口";
    log.warn("WebUSB 只读校验拿不到机型：" + msg);
  }
  /* 通路二：串口链路问一次型号 */
  try {
    var m2 = await probeModelViaSerial();
    if (m2){
      window.__camModel = m2;
      try { sessionStorage.setItem("camModel", m2); } catch (er){}
      log.ok("串口问询得到机型：" + m2);
      return modelVerified();
    }
  } catch (e){}
  return modelVerified();
}

function renderUsbGrid(st){
  if (!st || !$("kvModel")) return;
  $("usbGrid").classList.remove("hide");
  $("kvModel").textContent = st.model;
  $("kvSpeed").textContent = st.speed;
  $("kvLive").textContent = "0x" + st.live.toString(16).toUpperCase();
  $("kvSave").textContent = "0x" + st.saved10.toString(16).toUpperCase() + " / 0x" + st.saved11.toString(16).toUpperCase();
  $("kvFw").textContent = "OK";
  try { $("kvEp").textContent = "FF/A0/B0 · EP " + usbEp(st.dev, "out") + " / " + usbEp(st.dev, "in"); } catch (e){}
  if ($("btnUsbEnable")) $("btnUsbEnable").disabled = false;
  if ($("btnUsbDisable")) $("btnUsbDisable").disabled = false;
}

function modelGateReason(){
  var m = "";
  try { m = window.__camModel || sessionStorage.getItem("camModel") || ""; } catch (e){}
  if (!m) return "机型未知：两条路都还没成功过（第 1 步 WebUSB 与串口问询）。";
  return "机型校验未通过：读到 " + m + "，要求 " + MODEL_ALIASES.join(" 或 ") + "。";
}
var usbDev = null;

/* 在已授权设备里挑相机：优先服务模式，退而取串口模式 */
async function usbPickGranted(want){
  var devs = await navigator.usb.getDevices(), i, svc = null, cdc = null;
  for (i = 0; i < devs.length; i++){
    var d = devs[i];
    if (d.vendorId !== USB_VID) continue;
    if (d.productId === USB_PID) svc = svc || d;
    else if (d.productId === USB_PID_CDC) cdc = cdc || d;
  }
  if (want === "service") return svc;
  if (want === "cdc") return cdc;
  return svc || cdc;
}

/* 设备上有没有 FF/A0/B0 厂商接口（== 能不能走第 1 步的寄存器读写） */
function hasVendorIf(dev){
  try {
    var ifs = dev.configuration.interfaces, j, k;
    for (j = 0; j < ifs.length; j++)
      for (k = 0; k < ifs[j].alternates.length; k++){
        var a = ifs[j].alternates[k];
        if (a.interfaceClass === 0xFF && a.interfaceSubclass === 0xA0 && a.interfaceProtocol === 0xB0)
          return { num: ifs[j].interfaceNumber, alt: a.alternateSetting };
      }
  } catch (e) {}
  return null;
}

function pktShort(cmd){
  var b = new Uint8Array(16), i, s = 0;
  b[0] = 0x08; b[1] = 0x00; b[2] = 0xFF; b[3] = cmd;
  for (i = 1; i < 14; i++) s += b[i];
  b[14] = s & 0xFF; b[15] = 0x00;
  return b;
}
function pktSelector(value){
  var b = pktShort(0x34), i, s = 0;
  b[4] = 0x40; b[5] = 0x93;          /* 0x9340 小端 */
  b[6] = value & 0xFF; b[7] = (value >> 8) & 0xFF;
  b[8] = 0x10;
  for (i = 1; i < 14; i++) s += b[i];
  b[14] = s & 0xFF;
  return b;
}
function pktCbw(length){
  var b = new Uint8Array(31);
  b.set([0x55,0x53,0x42,0x43,0x00,0x01,0x02,0x03], 0);   /* "USBC" 010203 */
  b[8] = length & 0xFF; b[9] = (length >> 8) & 0xFF;
  b[10] = (length >> 16) & 0xFF; b[11] = (length >> 24) & 0xFF;
  b[12] = 0x80; b[14] = 0x0C; b[15] = 0xE5;
  return b;
}
function pktConfig(bank, live){
  var b = pktCbw(0x2000);
  b[17] = 0x3E; b[18] = bank;
  b[19] = 0x00; b[20] = 0x90;        /* 0x9000 */
  b[21] = 0x00; b[22] = 0x20;        /* 0x2000 */
  b[23] = live ? 0x02 : 0x00;
  return b;
}
function pktFwBlock(){
  var b = pktCbw(0x18);
  b[17] = 0xA3;
  return b;
}

function sumOk(buf){
  var i, s = 0;
  if (buf.length < 16) return false;
  for (i = 1; i < 14; i++) s += buf[i];
  return (s & 0xFF) === buf[14] && buf[15] === 0x00 &&
         buf[0] === 0x08 && buf[1] === 0x00 && buf[2] === 0xFF;
}

/* 打开相机的 FF/A0/B0 厂商接口。只认服务模式 04DA:2370：
   串口模式 04DA:FFFE 上没有厂商接口，调用方要用 usbPickGranted("cdc") 单独处理。 */
async function usbOpen(){
  if (!usbSupported()) throw new Error("当前环境不支持 WebUSB（需要桌面 Chrome / Edge，或安卓 Chrome + localhost / HTTPS）");
  if (usbDev && usbDev.opened) return usbDev;
  var dev = await usbPickGranted("service");
  if (!dev){
    /* 没授权过服务模式：把两种模式一起列进过滤器，让用户一次就能选中相机 */
    try {
      dev = await navigator.usb.requestDevice({ filters: [
        { vendorId: USB_VID, productId: USB_PID },
        { vendorId: USB_VID, productId: USB_PID_CDC }
      ] });
    } catch (e){
      if (e && e.name === "NotFoundError")
        throw new Error("没有找到兼容设备：确认相机已用 USB-C 连上，且已按第 1 步的说明进入服务模式（设备管理器里应出现 04DA:2370）。如果设备管理器显示的是 04DA:FFFE，说明相机已经在串口模式——直接用第 2 步的「连接串口」即可，不需要再做第 1 步。");
      throw e;
    }
  }
  if (dev.productId === USB_PID_CDC){
    /* 相机已在串口模式：认到了，但没有厂商接口 */
    var e2 = new Error("CDC_MODE");
    e2.cdcDevice = dev;
    throw e2;
  }
  await dev.open();
  if (dev.configuration === null) await dev.selectConfiguration(1);
  var found = hasVendorIf(dev);
  if (!found) throw new Error("设备 04DA:2370 上没有 FF/A0/B0 厂商接口——确认相机在服务模式，而不是已被别的程序（LUMIX Tether 等）占用");
  try {
    await dev.claimInterface(found.num);
  } catch (e){
    log.warn("claimInterface(" + found.num + ") 失败：" + (e && e.message || e));
  }
  if (found.alt !== 0){
    try {
      await dev.selectAlternateInterface(found.num, found.alt);
    } catch (e){
      log.warn("selectAlternateInterface(" + found.num + "," + found.alt + ") 失败：" + (e && e.message || e));
    }
  }
  usbDev = dev;
  var epsInfo = [];
  try {
    var altObj = dev.configuration.interfaces[found.num].alternates[found.alt];
    for (var ei = 0; ei < altObj.endpoints.length; ei++){
      var ep = altObj.endpoints[ei];
      epsInfo.push("ep" + ep.endpointNumber + ":" + ep.direction + "/" + ep.type + "(" + ep.packetSize + ")");
    }
  } catch (e){}
  log.ok("WebUSB 已连接 04DA:2370（cfg=" + (dev.configuration ? dev.configuration.configurationValue : "?") + " 接口 " + found.num + " alt=" + found.alt + " " + epsInfo.join(", ") + "）");
  return dev;
}

function usbEp(dev, dir){
  var ifs = dev.configuration.interfaces, i, j, ep;
  for (i = 0; i < ifs.length; i++)
    for (j = 0; j < ifs[i].alternates.length; j++){
      var eps = ifs[i].alternates[j].endpoints;
      for (var k = 0; k < eps.length; k++){
        ep = eps[k];
        if (dir === "out" && ep.direction === "out" && ep.type === "bulk") return ep.endpointNumber;
        if (dir === "in" && ep.direction === "in" && ep.type === "bulk") return ep.endpointNumber;
      }
    }
  return null;
}

function withTimeout(promise, ms, label){
  return new Promise(function(resolve, reject){
    var settled = false;
    var t = setTimeout(function(){
      if (!settled){ settled = true; reject(new Error(label + " 超时（" + ms + "ms）")); }
    }, ms);
    promise.then(function(v){
      if (!settled){ settled = true; clearTimeout(t); resolve(v); }
    }, function(e){
      if (!settled){ settled = true; clearTimeout(t); reject(e); }
    });
  });
}

async function ctrl(dev, wIndex){
  var res = await withTimeout(dev.controlTransferOut({ requestType: "vendor", recipient: "device",
    request: 0, value: 0, index: wIndex }, new Uint8Array(0)), 5000, "USB ctrl(" + wIndex + ")");
  return res.status;
}
async function bulkOut(dev, data){
  var epOut = usbEp(dev, "out");
  if (epOut === null) throw new Error("未找到 USB Bulk OUT 端点");
  var res = await withTimeout(dev.transferOut(epOut, data), 5000, "USB bulkOut(ep=" + epOut + ")");
  return res.status;
}
async function bulkIn(dev, len){
  var epIn = usbEp(dev, "in");
  if (epIn === null) throw new Error("未找到 USB Bulk IN 端点");
  var res = await withTimeout(dev.transferIn(epIn, len), 5000, "USB bulkIn(ep=" + epIn + ")");
  return new Uint8Array(res.data.buffer, res.data.byteOffset, res.data.byteLength);
}

async function usbExchange(dev, pkt, expectedCmd){
  var c0 = await ctrl(dev, 0);
  if (c0 !== "ok") log.warn("ctrl(0) status=" + c0);
  var bo = await bulkOut(dev, pkt);
  if (bo !== "ok") log.warn("bulkOut status=" + bo);
  await sleep(100);
  var c1 = await ctrl(dev, 1);
  if (c1 !== "ok") log.warn("ctrl(1) status=" + c1);
  var resp = await bulkIn(dev, 0x400);
  if (resp.length === 1 && resp[0] === 0x08){
    await ctrl(dev, 1);
    resp = await bulkIn(dev, 0x400);
  }
  if (resp.length < 16 || !sumOk(resp)) throw new Error("短包校验失败（长度 " + resp.length + "）");
  if (resp[3] !== expectedCmd) throw new Error("命令回显不符：期望 0x" + expectedCmd.toString(16) + "，得到 0x" + resp[3].toString(16));
  return resp;
}

function cswOk(csw, len){
  if (csw.length < 13) return false;
  var sig = String.fromCharCode(csw[0],csw[1],csw[2],csw[3]);
  if (sig !== "USBS" || csw[12] !== 0) return false;
  var resid = csw[8] | (csw[9] << 8) | (csw[10] << 16) | (csw[11] << 24);
  return resid === 0 || resid === len;
}

async function usbReadCbw(dev, cbw){
  var expected = cbw[8] | (cbw[9] << 8) | (cbw[10] << 16) | (cbw[11] << 24);
  await bulkOut(dev, cbw);
  await sleep(100);
  var data = await bulkIn(dev, Math.max(expected, 0x400));
  if (data.length !== expected) throw new Error("CBW 数据长度不符：" + data.length + " != " + expected);
  var csw = await bulkIn(dev, 0x400);
  if (csw.length === 0) csw = await bulkIn(dev, 0x400);
  if (!cswOk(csw, expected)) throw new Error("CSW 校验失败");
  return data;
}

function u16le(b, off){ return b[off] | (b[off + 1] << 8); }

/* ------------------------------------------- 直写后的内存读回校验（USB 厂商通道）---
   为什么不用 echo：真机上 shell 从不回显任何字符，所以「命令发出去了」不能
   当成「值写进去了」。这里换成读回判据——用服务模式的厂商接口把内存读回来，
   和期望值逐位比对。纯 WebUSB，不占用 WebSerial 的端口锁，也不依赖任何回显。

   已知能读的东西只有一类：配置块（CBW 0x3E + 0x9000/0x2000）。
   它被验证过的语义是「从窗口基址 0x9000 起的 0x2000 字节」，即偏移 0x680
   处就是 RAM 里的 word 9340。补丁写的 DRAM 地址（0x11C44xxxx 等）远在这个
   窗口之外，**没有证据表明这个 CBW 能改地址**，所以这里不假装能读它们：
   落在窗口内的走真读回，窗口外的明确标为「不可读回」，由调用方降级告警。 */

var SLOT_RE = /^(eq|ed)\s+([0-9A-Fa-f]+)\s+([0-9A-Fa-f]+)$/;
var WIN_BASE = 0x9000;
var WIN_LEN  = 0x2000;
var FULL32   = 0xFFFFFFFF;

/* 取值串里从 pos 开始的 8 个十六进制字符，按「最左字符是最高位」解析成 u32。
   这只是把 8 个字符当一个大端数字读，与内存字节序无关：eq 的 16 个字符
   本身就是「lo 的 8 个字符 | hi 的 8 个字符」两个独立字面量。 */
function hex32(hex, pos){
  var s = String(hex || "").substr(pos, 8), i, v = 0, d;
  while (s.length < 8) s += "0";
  for (i = 0; i < 8; i++){
    d = parseInt(s.charAt(i), 16);
    if (isNaN(d)) d = 0;
    v = v * 16 + d;
  }
  return v >>> 0;
}

/* 一条 eq/ed → 它在这个 qword 的 lo / hi 半个字上各自的期望值与掩码。
   eq <addr> <16 字符>：写满 8 字节，前 8 个字符是 hi，后 8 个字符是 lo。
       —— 因为 shell 的值串是「低地址字节写在最左边」的字节序列，
          前 4 个字节落在 qword 的低半（bit0..31），后 4 个字节落在高半。
          所以「前 8 个字符」对应 lo、「后 8 个字符」对应 hi。
   ed <addr> <8 字符>：写 4 字节，只覆盖落点那个半字（地址 %8 >= 4 就是 hi）。 */
function slotOf(line){
  var m = SLOT_RE.exec(line), va, isEq, hex, onHi;
  if (!m) return null;
  isEq = (m[1] === "eq");
  va = parseInt(m[2], 16);
  hex = String(m[3] || "");
  if (isEq){
    while (hex.length < 16) hex = "0" + hex;
    hex = hex.slice(-16);
    /* 前 8 个字符 = 低半（lo），后 8 个字符 = 高半（hi）。
       理由：命令行里的值串是「低地址字节在左」的字节序列，前 4 个字节
       落在 qword 的 bit0..bit31，也就是最左边那 8 个字符；
       而把 8 个字符当数字读时最左字符是最高位 —— 两者合起来，lo 就是
       前 8 个字符的十六进制面值。例：000000011E5B4000 → lo=0x1E5B4000、hi=0x00000001。 */
    return { va: va, wantLo: hex32(hex, 8), wantHi: hex32(hex, 0),
             maskLo: FULL32, maskHi: FULL32 };
  }
  while (hex.length < 8) hex = "0" + hex;
  hex = hex.slice(-8);
  onHi = (va % 8) >= 4;
  return {
    va: va,
    wantLo: onHi ? 0 : hex32(hex, 0),
    wantHi: onHi ? hex32(hex, 0) : 0,
    maskLo: onHi ? 0 : FULL32,
    maskHi: onHi ? FULL32 : 0
  };
}

/* 把整包折叠成「qword 地址 → {lo:{m,v}, hi:{m,v}}」。
   同一半字被多次写时按位或合并（后者覆盖前者的那些位），
   与 shell 顺序执行 eq/ed 的最终结果一致。 */
function foldExpects(slots){
  var map = {}, i, s, qa, rec;
  for (i = 0; i < slots.length; i++){
    s = slots[i];
    if (!s) continue;
    qa = s.va - (s.va % 8);
    rec = map[qa];
    if (!rec) rec = map[qa] = { lo:{ m:0, v:0 }, hi:{ m:0, v:0 } };
    rec.lo.m = (rec.lo.m | s.maskLo) >>> 0;
    rec.lo.v = ((rec.lo.v & ~s.maskLo) | (s.wantLo & s.maskLo)) >>> 0;
    rec.hi.m = (rec.hi.m | s.maskHi) >>> 0;
    rec.hi.v = ((rec.hi.v & ~s.maskHi) | (s.wantHi & s.maskHi)) >>> 0;
  }
  return map;
}

/* 只认窗口内的地址；窗口外返回 null，表示「这个通道读不了」，不是失败 */
function winOffset(addr, len){
  if (addr < WIN_BASE || addr + len > WIN_BASE + WIN_LEN) return null;
  return addr - WIN_BASE;
}

function u32le(b, off){
  return (b[off] | (b[off + 1] << 8) | (b[off + 2] << 16) | (b[off + 3] << 24)) >>> 0;
}

/* 读回校验。配置块每次拉 0x2000 字节，覆盖窗口内所有待验 qword，
   所以拿一次 CBW 服务整批地址，不做上百次往返。 */
async function verifyByReadback(dev, map, onStep){
  var addrs = [], qa, i, a, cfg = null, bad = [], unreadable = [];
  for (qa in map) if (Object.prototype.hasOwnProperty.call(map, qa)) addrs.push(Number(qa));
  addrs.sort(function(x, y){ return x - y; });
  for (i = 0; i < addrs.length; i++){
    a = addrs[i];
    if (onStep) onStep(i, addrs.length);
    var off = winOffset(a, 8);
    if (off === null){ unreadable.push(a); continue; }
    if (cfg === null){
      try { cfg = await usbReadCbw(dev, pktConfig(0x10, true)); }
      catch (e){ throw new Error("配置块读回失败：" + e.message); }
      if (cfg.length < WIN_LEN) throw new Error("配置块长度不符：" + cfg.length);
    }
    var lo = u32le(cfg, off), hi = u32le(cfg, off + 4), rec = map[a];
    var okLo = rec.lo.m ? ((lo & rec.lo.m) >>> 0) === ((rec.lo.v & rec.lo.m) >>> 0) : true;
    var okHi = rec.hi.m ? ((hi & rec.hi.m) >>> 0) === ((rec.hi.v & rec.hi.m) >>> 0) : true;
    if (!okLo || !okHi) bad.push({ a: a, lo: lo, hi: hi, rec: rec });
  }
  return { ok: bad.length === 0, bad: bad, unreadable: unreadable,
           checked: addrs.length - unreadable.length, total: addrs.length };
}

/* ------------------------------------------------- 串口读回（dq）---
   dq 是 shell 自己的命令，回复格式来自 tools/mlconsole.py:50
       ([0-9A-Fa-f]{16}):\s*([0-9A-Fa-f]{16})\s+([0-9A-Fa-f]{16})
   第 2 组是低 8 字节、第 3 组是高 8 字节。它读任何地址都行，补丁写的
   0x11C44xxxx 这类 DRAM 地址照样能读 —— 这是唯一能覆盖补丁站点的判据，
   而且与写入同一条链路：真没写进去，dq 必然读回旧值。 */
var DUMP_RE_SRC = "([0-9A-Fa-f]{16}):\\s*([0-9A-Fa-f]{16})\\s+([0-9A-Fa-f]{16})";

/* 能写就能读：WebSerial 的 port，或安卓那条 WebUSB CDC 兜底通路 */
function linkReady(){
  /* usb-cdc：安卓/桌面 WebUSB 兜底通路；
     native-serial：安卓 USB host 直连（navigator.serial 原生桥）——
     它开的是自己持有的原生端口，port.writable 永远为假，必须按 name 认，
     否则安卓上串口明明通了，安装按钮还是灰的。 */
  return !!(port && port.writable) ||
         !!(TRANSPORT && (TRANSPORT.name === "usb-cdc" || TRANSPORT.name === "native-serial"));
}

async function dqQword(addr, waitMs){
  if (!linkReady()) throw new Error("串口未打开");
  var base = rxAbs();
  await swrite("dq " + addr.toString(16) + "\r");
  var m = await waitRx(new RegExp(DUMP_RE_SRC), waitMs || 1500, base);
  if (!m) return null;
  var g = String(m[2]);
  return { lo: hex32(g, 8), hi: hex32(g, 0), raw: String(m[1]) };
}

async function verifyBySerial(map, onStep){
  var addrs = [], qa, i;
  for (qa in map) if (Object.prototype.hasOwnProperty.call(map, qa)) addrs.push(Number(qa));
  addrs.sort(function(x, y){ return x - y; });
  var bad = [], unreadable = [], checked = 0, fails = 0;
  for (i = 0; i < addrs.length; i++){
    if (onStep && i % 10 === 0) onStep(i, addrs.length);
    var a = addrs[i], got = null;
    try { got = await dqQword(a, 1500); } catch (e){ got = null; }
    if (!got){
      fails++;
      /* 连续三次没回话就判通道死，不把剩下的全等一遍（每个要 1.5 秒） */
      if (fails >= 3)
        return { ok: false, dead: true, bad: bad, unreadable: addrs.slice(i),
                 checked: checked, total: addrs.length };
      unreadable.push(a); continue;
    }
    fails = 0; checked++;
    var rec = map[a];
    var okLo = rec.lo.m ? ((got.lo & rec.lo.m) >>> 0) === ((rec.lo.v & rec.lo.m) >>> 0) : true;
    var okHi = rec.hi.m ? ((got.hi & rec.hi.m) >>> 0) === ((rec.hi.v & rec.hi.m) >>> 0) : true;
    if (!okLo || !okHi) bad.push({ a: a, lo: got.lo, hi: got.hi, rec: rec });
  }
  return { ok: bad.length === 0 && checked > 0, bad: bad, unreadable: unreadable,
           checked: checked, total: addrs.length };
}


/* ----------------------------------------- 串口 Option Word 0x9340 读写与复原 ---
   正常按电源开关关机时，相机固件会把 live eep_ow RAM 镜像刷写回闪存（bank 0x10/0x11）。
   因此第 1 步写完 0x9340=1 后，若不将其归零就正常关机，0x9340=1 会持久化并导致每次
   正常开机都停在 04DA:FFFE 串口模式。串口连上后立即 write_ow 9340 0 不会中断当前串口会话，
   且可确保下次关机时把 0000 写回闪存（详见 issue #2）。 */
function parseOwWord(raw, cmdText){
  var lines = String(raw || "").replace(/\x1b\[[0-9;]*[A-Za-z]/g, "").split(/\r?\n/);
  var cmdNorm = String(cmdText || "").trim().toLowerCase();
  for (var i = lines.length - 1; i >= 0; i--){
    var s = lines[i].trim();
    if (!s || s === ">") continue;
    if (s.endsWith(">")){
      if (/^[0-9a-fA-F]{1,4}>$/.test(s)) s = s.slice(0, -1);
      else continue;
    }
    if (cmdNorm && s.toLowerCase() === cmdNorm) continue;
    var sep = Math.max(s.lastIndexOf(":"), s.lastIndexOf("="));
    var tok = sep >= 0 ? s.slice(sep + 1).trim() : s;
    if (sep >= 0){
      tok = tok.split(/\s+/)[0] || "";
    } else {
      var parts = tok.split(/\s+/);
      tok = parts[parts.length - 1] || "";
    }
    tok = tok.replace(/^0x/i, "");
    if (!/^[0-9a-fA-F]{1,4}$/.test(tok)) continue;
    return parseInt(tok, 16);
  }
  return null;
}

async function probeVersionViaSerial(){
  if (!linkReady()) return { model: "", version: "" };
  var base = rxAbs();
  await swrite("version\r");
  var t0 = Date.now(), buf = "", model = "", ver = "";
  while (Date.now() - t0 < 2000){
    await sleep(120);
    buf = rx.slice(Math.max(0, base - rxDropped));
    var mm = buf.match(/Modelname\s*[:=]\s*(DC-[A-Z0-9]+)/i);
    if (mm) model = mm[1];
    var mv = buf.match(/Version\s*[:=]\s*([0-9A-Za-z]+)/i);
    if (mv) ver = mv[1];
    if (model && ver) break;
    if (buf.length > 800) break;
  }
  if (model){
    window.__camModel = model;
    try { sessionStorage.setItem("camModel", model); } catch (e){}
  }
  if (ver) window.__camVersion = ver;
  return { model: model, version: ver };
}

async function readOwWordSerial(addrHex, waitMs){
  if (!linkReady()) throw new Error("串口未打开");
  var cmd = "read_ow " + addrHex;
  var base = rxAbs();
  await swrite(cmd + "\r");
  var t0 = Date.now(), limit = waitMs || 2000;
  while (Date.now() - t0 < limit){
    await sleep(120);
    var tail = rx.slice(Math.max(0, base - rxDropped));
    var val = parseOwWord(tail, cmd);
    if (val !== null) return val;
  }
  return null;
}

async function restoreUsbSelectorViaSerial(opts){
  opts = opts || {};
  if (!linkReady()) throw new Error("串口未打开");
  var info = await probeVersionViaSerial();
  if (!isTargetModel(info.model) || info.version !== "0210"){
    throw new Error("机型或固件不匹配（要求 DC-S9 / 0210，实际 model=" + (info.model || "?") + " version=" + (info.version || "?") + "），已拒绝写入");
  }
  var before = await readOwWordSerial("9340", 2000);
  if (before !== 0 && before !== 1){
    throw new Error("read_ow 9340 读回异常（" + (before === null ? "无响应" : ("0x" + before.toString(16))) + "），已拒绝写入");
  }
  if (before === 0){
    log.ok("串口检查：Option Word 0x9340 已是 0000（无需写入）");
    return { before: 0, after: 0, changed: false };
  }
  if (opts.confirm && !window.confirm(T("restoreUsbConfirm"))) return { cancelled: true, before: 1, after: 1, changed: false };
  await swrite("write_ow 9340 0\r");
  await sleep(350);
  var after = await readOwWordSerial("9340", 2000);
  if (after !== 0){
    throw new Error("write_ow 9340 0 后回读失败（期望 0000，得到 " + (after === null ? "无响应" : ("0x" + after.toString(16))) + "）");
  }
  log.ok("串口复原通过：Option Word 0x9340 已从 0001 归零为 0000（已回读确认）");
  return { before: 1, after: 0, changed: true };
}


async function usbProbe(){
  var dev = await usbOpen();
  log.info("只读校验 [1/6] 发送 0x02 读取机型…");
  var p02 = await usbExchange(dev, pktShort(0x02), 0x03);
  /* 应答为 16 字节头：0x08 0x00 0xFF [cmd] payload... csum 0x00；
     cmd 回显在第 3 字节（usbExchange 用 resp[3] 校验），机型串从第 4 字节起 7 字节。
     旧 slice(0,7) 把 "08 00 FF 03" 头当机型，真机永远判不等 —— 这是"机型识别不是 DSCD641"的根因。 */
  var model = String.fromCharCode.apply(null, Array.prototype.slice.call(p02, 4, 11)).replace(/\u0000+$/,"");
  try { window.__camModel = model; sessionStorage.setItem("camModel", model); } catch (e){}
  log.info("只读校验 [2/6] 机型=" + (model || "(空)") + "，发送 0x73 握手…");
  await usbExchange(dev, pktShort(0x73), 0x74);
  log.info("只读校验 [3/6] 读取固件信息块 (CBW 0xA3)…");
  await usbReadCbw(dev, pktFwBlock());
  log.info("只读校验 [4/6] 读取 RAM 配置块 (bank 0x10 live)…");
  var live = u16le(await usbReadCbw(dev, pktConfig(0x10, true)), 0x680);
  log.info("只读校验 [5/6] 读取 EEPROM 存档 (bank 0x10)…");
  var saved10 = u16le(await usbReadCbw(dev, pktConfig(0x10, false)), 0x680);
  log.info("只读校验 [6/6] 读取 EEPROM 存档 (bank 0x11)…");
  var saved11 = u16le(await usbReadCbw(dev, pktConfig(0x11, false)), 0x680);
  var speed = "unknown";
  try { speed = dev.speed || "unknown"; } catch (e){}
  log.ok("只读校验完成：model=" + model + " · RAM 9340=0x" + live.toString(16) + " · EEPROM(10/11)=0x" + saved10.toString(16) + "/0x" + saved11.toString(16));
  return { dev: dev, model: model, modelRaw: Array.prototype.slice.call(p02, 0, 16), live: live, saved10: saved10, saved11: saved11, speed: speed };
}

async function usbSetSelector(value){
  var st = await usbProbe();
  if (!isTargetModel(st.model)) throw new Error("机型不是 " + MODEL_ALIASES.join("/") + "（读到 " + st.model + "）");
  if ((st.live !== 0 && st.live !== 1) || (st.saved10 !== 0 && st.saved10 !== 1) || (st.saved11 !== 0 && st.saved11 !== 1)){
    throw new Error("9340 数值异常（live=0x" + st.live.toString(16) + " saved=0x" + st.saved10.toString(16) + "/0x" + st.saved11.toString(16) + "），拒绝写入");
  }
  var savedWasOn = (st.saved10 !== 0 || st.saved11 !== 0);
  if (value === 1 && savedWasOn){
    throw new Error("EEPROM 存档中 9340 已是 1（可能此前开启串口后正常关机过）。请点「还原 RAM 9340=0」（或在第 2 步点「恢复正常 USB」），然后拔线并正常拨动开关关机即可恢复。");
  }
  if (st.live === value) return { st: st, already: true, live: st.live, savedWasOn: savedWasOn };
  var ack = await usbExchange(st.dev, pktSelector(value), 0x01);
  /* 期望 payload（第 4..13 字节，共 10 字节）全零，与 mlservice.py 的 ack != b"\x00" * 10 一致 */
  var zeros = true, i;
  for (i = 4; i < 14; i++) if (ack[i] !== 0x00) { zeros = false; break; }
  if (!zeros) log.warn("ACK payload 不是全零：" + Array.prototype.join.call(ack.slice(4, 14), ","));
  var after = u16le(await usbReadCbw(st.dev, pktConfig(0x10, true)), 0x680);
  if (after !== value) throw new Error("写后回读不符：期望 " + value + "，得到 " + after);
  var s10 = u16le(await usbReadCbw(st.dev, pktConfig(0x10, false)), 0x680);
  var s11 = u16le(await usbReadCbw(st.dev, pktConfig(0x11, false)), 0x680);
  if (s10 !== st.saved10 || s11 !== st.saved11) throw new Error("EEPROM 存档被意外改动，立即断电");
  return { st: st, already: false, live: after, savedWasOn: savedWasOn };
}


/* Mirror log lines into APP.logs so a language re-render keeps history. */
(function(){
  function wrap(method, cls){
    var fn = log[method];
    log[method] = function(s){ APP.logs.push({cls: cls, text: String(s)}); if (fn) return fn.call(log, s); };
  }
  wrap("info","i"); wrap("ok","s"); wrap("err","e"); wrap("warn","w"); wrap("plain","");
})();

/* =====================================================================
   Archive-based bilingual activator (schema 11)
   ===================================================================== */
var APP = { lang: "zh", data: null, busy: false, mods: {}, logs: [], connected: false };

var I18N = {
  zh: {
    title: "LUMIX DC-S9 已过实拍模块激活器", sub: "纯 RAM 写入 · 功能激活与视频制式双分类 · 全部补丁来自 已过实拍/ 归档",
    badgeRam: "100% 纯 RAM · 断电即复原", badgeFw: "仅 DC-S9 固件 0210", lang: "ENGLISH",
    s1: "① 开启临时串口（可选）", s1h: "相机已经是 04DA:FFFE / COMx 串口模式可跳过。WebUSB 04DA:2370 写 live RAM 的 Option Word 0x9340=1；注意：写入后请保持相机开机并拔插 USB 连第 2 步（连接后会自动把 9340 归零），切勿在归零前正常关机，否则关机保存会把 9340=1 刷进闪存。",
    usbProbe: "连接并只读校验", usbOn: "写入 RAM 9340=1 开启串口", usbOff: "还原 RAM 9340=0",
    s2: "② 连接相机串口", conn: "连接相机串口", disc: "断开", notConn: "未连接", connected: "已连接",
    restoreUsb: "恢复正常 USB (9340→0)",
    restoreUsbConfirm: "确认通过串口将 DC-S9 (0210) Option Word 0x9340 归零为 0000 以恢复正常 USB？",
    restoreUsbOk: "已将 0x9340 归零为 0000（回读通过）。请拔掉 USB 线，用电源开关正常关机（不要先抠电池，正常关机会把 0000 写回闪存），等待 10–30 秒后再开机即可恢复正常 USB。",
    restoreUsbAlready: "0x9340 已是 0000。若此前卡在 04DA:FFFE，请拔掉 USB 线并用电源开关正常关机一次，再重新开机即可恢复正常 USB。",
    restoreUsbAutoCleared: "已自动将 0x9340 归零为 0000（当前串口会话不受影响，关机不会卡死 04DA:FFFE）",
    sel1Next: "请保持相机开机（切勿关机），拔插 USB 线后直接连第 2 步。",
    sel0PowerOff: "EEPROM 存档中 9340 此前为 1：请拔掉 USB 线，用电源开关正常关机一次（把 0000 写回闪存），再开机即可恢复正常 USB。",
    s2h: "桌面 Chrome / Edge 走 WebSerial（115200 8N1）；安卓走原生串口或 WebUSB CDC。连接后自动校验 DC-S9 / 0210 并将 0x9340 归零，若相机已卡在 04DA:FFFE 也可直接点「恢复正常 USB」。",
    model: "机型", ops: "写入条数", version: "归档版本",
    s3: "③ 已过实拍模块",
    fn: "功能激活", fnH: "菜单、画质与辅助功能：ProRes 菜单、0% NR、静态画质、蓝牙闪光灯等。",
    vd: "视频制式", vdH: "传感器读出与录制规格：3K/6K Open Gate、CinemaScope、HFR、H.264 4:2:2。",
    install: "安装到 RAM", installing: "写入中…", preview: "查看写入计划", opsUnit: "条写入",
    needConn: "请先连接串口并校验机型", confirm: "确认向相机 RAM 写入", cancel: "取消",
    self: "效果自观", trig: "安装后需切一次 Photo Style / 菜单刷新", author: "作者", onlyVideo: "视频专用",
    btWarn: "蓝牙闪光灯：需 BLE 灯；ADI 与 BLE 固定功率二选一（共用同一入口，后装者接管）。", depWarn: "依赖层：须先安装 S6_3kog_2880。",
    rawNote: "已实测，无需效果自观标注。", doneOk: "写入并回读通过", doneBad: "回读不符，请检查日志并断电复原",
    logTitle: "协议日志", clear: "清空", copy: "复制", langSuffix: "已切换为简体中文",
    restoreHint: "万能复原：确认 0x9340 已归零（连接第 2 步会自动归零，或点「恢复正常 USB」），拔线并正常关机 → 取下电池等待 5 秒 → 装回开机。全部模块补丁只驻留易失性 RAM。",
    advanced: "高级 / 动态工具：bt_flash_gatt（GATT 热补丁，968 字节运行期注入）不是静态 qword 计划，请使用归档的 Python 工具，不在网页中下发。",
    precheckFail: "离线预检失败", noModel: "串口已连接，但未读到 DC-S9 机型，安装已锁定。"
  },
  en: {
    title: "LUMIX DC-S9 Verified Module Activator", sub: "RAM-only writes · Feature activation and video formats · Every operation comes from the verified archive",
    badgeRam: "100% RAM-only · power off to restore", badgeFw: "DC-S9 firmware 0210 only", lang: "中文",
    s1: "① Enable the temporary serial port (optional)", s1h: "Skip if the camera already exposes 04DA:FFFE / COMx. WebUSB 04DA:2370 writes RAM Option Word 0x9340=1. Keep the camera ON and reconnect USB for Step 2 (which auto-clears 9340 back to 0) — do NOT power off before clearing 9340, as normal power-off flushes eep_ow to flash.",
    usbProbe: "Connect and read-only check", usbOn: "Write RAM 9340=1 to enable serial", usbOff: "Restore RAM 9340=0",
    s2: "② Connect to the camera serial port", conn: "Connect camera serial", disc: "Disconnect", notConn: "Disconnected", connected: "Connected",
    restoreUsb: "Restore Normal USB (9340→0)",
    restoreUsbConfirm: "Reset DC-S9 (0210) Option Word 0x9340 to 0000 over serial to restore normal USB?",
    restoreUsbOk: "Option Word 0x9340 reset to 0000 and verified. Unplug USB, switch the camera OFF normally with the power switch (do NOT pull the battery first — normal power-off saves 0000 back to flash), wait 10–30 s, then power back on.",
    restoreUsbAlready: "Option Word 0x9340 is already 0000. If USB was previously stuck in 04DA:FFFE, unplug USB, power OFF normally with the switch, wait 10 s, and power back on.",
    restoreUsbAutoCleared: "Auto-cleared 0x9340 to 0000 (current serial session stays active; powering off will not lock USB in 04DA:FFFE)",
    sel1Next: "Keep the camera ON (do NOT power off), unplug and replug USB, then connect in Step 2.",
    sel0PowerOff: "Saved EEPROM previously held 9340=1: unplug USB and switch the camera OFF normally with the power switch (saves 0000 back to flash), then power back on.",
    s2h: "Desktop Chrome / Edge use WebSerial at 115200 8N1; Android uses the native bridge or WebUSB CDC. Connecting verifies DC-S9 / 0210 and auto-clears 0x9340 back to 0; if already stuck in 04DA:FFFE, click Restore Normal USB.",
    model: "Model", ops: "Writes", version: "Archive version",
    s3: "③ Verified modules",
    fn: "Feature activation", fnH: "Menus, image quality and assist features: ProRes menu, 0% NR, still quality, Bluetooth flash and more.",
    vd: "Video formats", vdH: "Sensor readout and recording formats: 3K/6K Open Gate, CinemaScope, HFR and H.264 4:2:2.",
    install: "Install to RAM", installing: "Writing…", preview: "Show write plan", opsUnit: "writes",
    needConn: "Connect serial and verify the model first", confirm: "Write the following module to camera RAM", cancel: "Cancel",
    self: "Judge the effect visually yourself", trig: "Switch Photo Style / refresh the menu once after install", author: "Author", onlyVideo: "Video only",
    btWarn: "Bluetooth flash: a BLE lamp is required; ADI and fixed-power BLE are mutually exclusive (same hook entry, the last install wins).", depWarn: "Dependency layer: install S6_3kog_2880 first.",
    rawNote: "Measured and verified; no visual self-judgement note is needed.", doneOk: "Written and read-back verified", doneBad: "Read-back mismatch; inspect logs and power-cycle",
    logTitle: "Protocol log", clear: "Clear", copy: "Copy", langSuffix: "Switched to English",
    restoreHint: "Universal restore: ensure 0x9340 is 0 (auto-cleared on Step 2 connect, or click Restore Normal USB), unplug USB and power off normally → remove the battery for 5 seconds → reinstall and boot. All module patches live only in volatile RAM.",
    advanced: "Advanced / dynamic tool: bt_flash_gatt (GATT hot-patch, 968-byte live injection) is not a static qword plan. Use the archived Python tool; it is not transmitted by this page.",
    precheckFail: "Offline preflight failed", noModel: "Serial connected, but no DC-S9 model was reported. Installation stays locked."
  }
};
function T(k){ return I18N[APP.lang][k] || k; }
function esc(s){ return String(s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;"); }

function loadPayload(){
  if (typeof window.S9_PAYLOAD !== "string") throw new Error("payload.js is not loaded");
  var d = JSON.parse(new TextDecoder("utf-8").decode(INFLATE.inflate(b64ToBytes(window.S9_PAYLOAD))));
  if (d.schema !== 11) throw new Error("payload schema mismatch: need 11, got " + d.schema);
  S9 = { ranges: d.wr, ee: d.ee };
  APP.data = d;
  APP.mods = {};
  d.modules.forEach(function(m){ APP.mods[m.id] = m; });
  return d;
}

function buildPlan(m){
  var lines = [], map = {}, i, o, va, size, val, line;
  for (i = 0; i < m.ops.length; i++){
    o = m.ops[i]; va = vaOf(o[0]); size = o[1]; val = String(o[2]);
    var why = rangeOk(va, size);
    if (why) throw new Error(T("precheckFail") + " " + m.id + " #" + i + " @0x" + va.toString(16) + ": " + why);
    if (size === 8){
      while (val.length < 16) val = "0" + val;
      if (val.length !== 16) throw new Error("bad qword width " + m.id);
      line = "eq " + hex9(va) + " " + val;
    } else if (size === 4){
      while (val.length < 8) val = "0" + val;
      if (val.length !== 8) throw new Error("bad dword width " + m.id);
      line = "ed " + hex9(va) + " " + val;
    } else throw new Error("unsupported width " + size);
    lines.push(line);
  }
  for (i = 0; i < lines.length; i++){
    var sl = slotOf(lines[i]); if (sl) map = mergeExpect(map, sl);
  }
  return { lines: lines, map: map };
}
function mergeExpect(map, s){
  var qa = s.va - (s.va % 8), rec = map[qa];
  if (!rec) rec = map[qa] = { lo:{m:0,v:0}, hi:{m:0,v:0} };
  rec.lo.m = (rec.lo.m | s.maskLo) >>> 0;
  rec.lo.v = ((rec.lo.v & ~s.maskLo) | (s.wantLo & s.maskLo)) >>> 0;
  rec.hi.m = (rec.hi.m | s.maskHi) >>> 0;
  rec.hi.v = ((rec.hi.v & ~s.maskHi) | (s.wantHi & s.maskHi)) >>> 0;
  return map;
}
function badgeHtml(m){
  var b = '<span class="badge">' + m.n + ' ' + T("opsUnit") + '</span>';
  if (m.effect_self_observe) b += '<span class="badge amber">' + T("self") + '</span>';
  if (m.needs_trigger) b += '<span class="badge blue">' + T("trig") + '</span>';
  if (m.id === "S1_nr0_full") b += '<span class="badge red">' + T("onlyVideo") + '</span>';
  if (m.author) b += '<span class="badge">' + T("author") + ' ' + esc(m.author) + '</span>';
  if (m.flags.some(function(f){ return f.indexOf("bluetooth") >= 0; })) b += '<span class="badge amber">BLE</span>';
  return b;
}
function moduleName(m){ return APP.lang === "zh" ? (m.zh || m.name) : (m.en || m.name); }
function moduleDesc(m){ return APP.lang === "zh" ? (m.desc_zh || "") : (m.desc_en || ""); }
function moduleHtml(m){
  var note = "";
  if (m.id === "bt_flash_adi_ttl" || m.id === "bt_flash_ble_fixed") note = '<p class="warnline">' + T("btWarn") + '</p>';
  if (m.id === "S6_3kog_2880_lv_3to2") note = '<p class="warnline">' + T("depWarn") + '</p>';
  if (m.id === "S14_raw14bit_photo") note = '<p class="okline">' + T("rawNote") + '</p>';
  var rows = m.ops.map(function(o){
    return '<tr><td class="mono">0x' + hex9(vaOf(o[0])) + '</td><td>' + (o[1] * 8) + ' bit</td><td class="mono">' + esc(o[2]) + '</td></tr>';
  }).join("");
  var can = linkReady() && modelVerified() && !APP.busy;
  return '<article class="module" data-id="' + m.id + '" data-cat="' + m.cat + '"><div class="mtop"><h3>' + esc(moduleName(m)) + '</h3><span class="mid mono">' + m.id + '</span></div>' +
    '<div class="badges">' + badgeHtml(m) + '</div><p class="desc">' + esc(moduleDesc(m)) + '</p>' + note +
    '<details><summary>' + T("preview") + '</summary><div class="optable"><table><thead><tr><th>VA</th><th>Width</th><th>Value</th></tr></thead><tbody>' + rows + '</tbody></table></div></details>' +
    '<div class="btn-row"><button class="primary btnInstall" data-id="' + m.id + '"' + (can ? '' : ' disabled') + '>' + T("install") + '</button><span class="status" id="st_' + m.id + '"></span></div></article>';
}
function renderApp(){
  var app = document.getElementById("app"); if (!app || !APP.data) return;
  var d = APP.data, fn = d.modules.filter(function(m){ return m.cat === "function"; }), vd = d.modules.filter(function(m){ return m.cat === "video"; });
  var lang = localStorage.getItem("s9_lang"); if (lang === "en" || lang === "zh") APP.lang = lang;
  document.documentElement.lang = APP.lang === "zh" ? "zh-CN" : "en";
  document.title = T("title");
  var h = '<header><div class="hrow"><div><h1>' + T("title") + '</h1><p class="sub">' + T("sub") + '</p></div><button id="btnLang" class="lang" title="Switch language">' + T("lang") + '</button></div>' +
    '<div class="badges"><span class="badge ok">' + T("badgeRam") + '</span><span class="badge red">' + T("badgeFw") + '</span><span class="badge">schema ' + d.schema + ' · v' + esc(d.version) + '</span></div></header>' +
    '<section class="card"><h2>' + T("s1") + '</h2><p class="hint">' + T("s1h") + '</p><div class="btn-row"><button id="btnUsbProbe" class="blue">' + T("usbProbe") + '</button><button id="btnUsbEnable" class="primary" disabled>' + T("usbOn") + '</button><button id="btnUsbDisable" disabled>' + T("usbOff") + '</button></div><div id="usbMsg"></div></section>' +
    '<section class="card"><h2>' + T("s2") + '</h2><p class="hint">' + T("s2h") + '</p><div class="btn-row"><button id="btnSerialConnect" class="primary">' + T("conn") + '</button><button id="btnSerialDisconnect" disabled>' + T("disc") + '</button><button id="btnSerialRestoreUsb" disabled>' + T("restoreUsb") + '</button><span id="serialBadge" class="badge">' + T("notConn") + '</span></div><div id="serialMsg"></div>' +
    '<div class="kv-grid"><div class="kv"><div class="k">' + T("model") + '</div><div class="v" id="kvModel">-</div></div><div class="kv"><div class="k">' + T("ops") + '</div><div class="v" id="kvTotal">' + d.modules.length + ' modules</div></div><div class="kv"><div class="k">' + T("version") + '</div><div class="v">v' + esc(d.version) + '</div></div></div></section>' +
    '<section class="card"><h2>' + T("s3") + '</h2><h3 class="cat">' + T("fn") + ' · ' + fn.length + '</h3><p class="hint">' + T("fnH") + '</p><div id="catFunction" class="mlist">' + fn.map(moduleHtml).join("") + '</div>' +
    '<h3 class="cat">' + T("vd") + ' · ' + vd.length + '</h3><p class="hint">' + T("vdH") + '</p><div id="catVideo" class="mlist">' + vd.map(moduleHtml).join("") + '</div>' +
    '<p class="warnline">' + T("advanced") + '</p><p class="hint">' + T("restoreHint") + '</p></section>' +
    '<section class="card"><h2>' + T("logTitle") + '</h2><div class="btn-row"><button id="btnClearLog">' + T("clear") + '</button><button id="btnCopyLog">' + T("copy") + '</button></div><div class="log-box" id="logBox"></div></section>';
  app.innerHTML = h;
  log.bind(document.getElementById("logBox"));
  APP.logs.forEach(function(it){ log.add(it.cls, it.text); });
  bindUI();
  setConnected(APP.connected);
}
function bindUI(){
  document.getElementById("btnLang").onclick = function(){
    APP.lang = APP.lang === "zh" ? "en" : "zh";
    try { localStorage.setItem("s9_lang", APP.lang); } catch(e){}
    renderApp();
  };
  document.getElementById("btnUsbProbe").onclick = async function(){
    try { var st = await usbProbe(); document.getElementById("btnUsbEnable").disabled = false; document.getElementById("btnUsbDisable").disabled = false;
      say("usbMsg", "ok", "model=" + esc(st.model) + " · RAM 9340=0x" + st.live.toString(16)); refreshModel(); }
    catch(e){ var msg = String(e && e.message || e); log.err("只读校验失败：" + msg); say("usbMsg", "err", esc(msg)); }
  };
  async function sel(v){
    try {
      var r = await usbSetSelector(v);
      var val = r.already ? v : r.live;
      log.ok("写入完成：RAM 9340=0x" + val.toString(16));
      var extra = "";
      if (v === 1) extra = " · " + T("sel1Next");
      else if (v === 0 && r.savedWasOn) extra = " · " + T("sel0PowerOff");
      say("usbMsg", "ok", "RAM 9340=0x" + val.toString(16) + " · EEPROM save unchanged" + extra);
      refreshModel();
    }
    catch(e){ var msg = String(e && e.message || e); log.err("写入 RAM 9340=" + v + " 失败：" + msg); say("usbMsg", "err", esc(msg)); }
  }
  document.getElementById("btnUsbEnable").onclick = function(){ sel(1); };
  document.getElementById("btnUsbDisable").onclick = function(){ sel(0); };
  document.getElementById("btnSerialConnect").onclick = async function(){
    try {
      await transportOpen();
      var m = await probeModelViaSerial();
      if (!m){ try { m = await probeModelViaSerial(); } catch(e){} }
      if (m){
        window.__camModel = m;
        try { sessionStorage.setItem("camModel", m); } catch(e){}
      }
      var autoNote = "";
      if (m && isTargetModel(m)){
        try {
          var clr = await restoreUsbSelectorViaSerial({ confirm: false });
          if (clr && clr.changed) autoNote = " · " + T("restoreUsbAutoCleared");
        } catch(ce){
          log.warn("串口自动归零 0x9340 跳过：" + String(ce && ce.message || ce));
        }
      }
      APP.connected = linkReady();
      renderApp();
      if (m) say("serialMsg", "ok", T("model") + ": <b>" + esc(m) + "</b>" + esc(autoNote));
      else say("serialMsg", "err", T("noModel"));
    } catch(e){ say("serialMsg", "err", esc(e.message || e)); APP.connected = false; }
  };
  document.getElementById("btnSerialRestoreUsb").onclick = async function(){
    if (APP.busy) return;
    try {
      APP.busy = true; setConnected(true);
      var r = await restoreUsbSelectorViaSerial({ confirm: true });
      APP.busy = false; setConnected(true);
      if (r.cancelled) return;
      say("serialMsg", "ok", esc(r.changed ? T("restoreUsbOk") : T("restoreUsbAlready")));
    } catch(e){
      APP.busy = false; setConnected(true);
      var msg = String(e && e.message || e);
      log.err("恢复正常 USB 失败：" + msg);
      say("serialMsg", "err", esc(msg));
    }
  };
  document.getElementById("btnSerialDisconnect").onclick = async function(){
    try { await transportClose(); } catch(e){}
    APP.connected = false; setConnected(false); renderApp();
  };
  document.getElementById("btnClearLog").onclick = function(){ APP.logs = []; var b = document.getElementById("logBox"); if (b) b.innerHTML = ""; };
  document.getElementById("btnCopyLog").onclick = function(){ try { navigator.clipboard.writeText(APP.logs.map(function(x){ return x.text.replace(/<[^>]+>/g, ""); }).join("\n")); } catch(e){} };
  Array.prototype.forEach.call(document.querySelectorAll(".btnInstall"), function(b){ b.onclick = function(){ runModule(b.getAttribute("data-id")); }; });
  bindAppleLog();
}
function bindAppleLog(){
  /* log.add writes DOM; mirror plain text for copy and language rerender */
  if (log.__wrapped) return;
  var orig = log.add; 
}
function refreshModel(){
  var el = document.getElementById("kvModel"); if (el){
    var m = ""; try { m = window.__camModel || sessionStorage.getItem("camModel") || ""; } catch(e){}
    el.textContent = m || "-";
  }
}
function setConnected(on){
  var sb = document.getElementById("serialBadge"); if (sb){ sb.className = "badge" + (on && linkReady() ? " ok" : ""); sb.textContent = (on && linkReady()) ? T("connected") : T("notConn"); }
  var bc = document.getElementById("btnSerialConnect"), bd = document.getElementById("btnSerialDisconnect"), br = document.getElementById("btnSerialRestoreUsb");
  if (bc) bc.disabled = false; if (bd) bd.disabled = !(on && linkReady()); if (br) br.disabled = APP.busy || !(on && linkReady());
  refreshModel();
  Array.prototype.forEach.call(document.querySelectorAll(".btnInstall"), function(b){
    b.disabled = APP.busy || !(linkReady() && modelVerified()); b.textContent = APP.busy ? T("installing") : T("install");
  });
}
async function runModule(id){
  if (APP.busy) return;
  var m = APP.mods[id]; if (!m) return;
  var st = document.getElementById("st_" + id);
  try {
    var plan = buildPlan(m);
    if (!linkReady() || !modelVerified()){ if (st) st.textContent = T("needConn"); return; }
    var cmsg = T("confirm") + "\n" + moduleName(m) + " (" + m.n + " " + T("opsUnit") + ")";
    if (m.effect_self_observe) cmsg += "\n" + T("self");
    if (!window.confirm(cmsg)) return;
    APP.busy = true; setConnected(true);
    if (st) st.textContent = T("installing");
    log.add("i", "START " + m.id + " (" + plan.lines.length + " writes)");
    var probeAddr = plan.lines.length ? (parseInt(plan.lines[0].split(" ")[1], 16) & ~7) >>> 0 : 0;
    for (var i = 0; i < plan.lines.length; i++){
      await swrite(plan.lines[i] + "\r");
      await sleep(plan.lines[i].slice(0, 2) === "eq" ? 155 : 125);
      if (i % 10 === 0 && st) st.textContent = T("installing") + " " + (i + 1) + "/" + plan.lines.length;
    }
    await sleep(300);
    var vr = await verifyBySerial(plan.map, null);
    APP.busy = false; setConnected(true);
    if (st){ st.textContent = vr.ok ? T("doneOk") : T("doneBad"); st.className = "status " + (vr.ok ? "ok" : "err"); }
    log.add(vr.ok ? "s" : "e", "READBACK " + m.id + ": " + vr.checked + "/" + vr.total + (vr.ok ? " OK" : " MISMATCH"));
  } catch(e){
    APP.busy = false; setConnected(true);
    if (st){ st.textContent = String(e.message || e); st.className = "status err"; }
    log.add("e", "ERROR " + id + ": " + String(e.message || e));
  }
}

window.__archive = { load: function(){ var d = loadPayload(); renderApp(); return d; }, buildPlan: buildPlan, state: APP };
if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", function(){ try { loadPayload(); renderApp(); } catch(e){ var a = document.getElementById("app"); if (a) a.textContent = "Payload error: " + e.message; } });
else { try { loadPayload(); renderApp(); } catch(e){ var a2 = document.getElementById("app"); if (a2) a2.textContent = "Payload error: " + e.message; } }
