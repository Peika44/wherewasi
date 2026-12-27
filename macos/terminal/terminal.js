'use strict';
const terminal = new Terminal({
  fontFamily: 'Menlo, monospace', fontSize: 14, lineHeight: 1.18,
  cursorBlink: true, scrollback: 8000, macOptionIsMeta: false,
  theme: { background: '#15201f', foreground: '#edf5f0', cursor: '#98e6be',
    selectionBackground: '#486960', blue: '#85bffa', green: '#8adeb1',
    red: '#ff938b', yellow: '#ebd196', magenta: '#dfadfa', cyan: '#88d6db' }
});
const fit = new FitAddon.FitAddon();
terminal.loadAddon(fit);
const screenElement = document.getElementById('screen');
terminal.open(screenElement);
const send = payload => window.webkit.messageHandlers.pty.postMessage(payload);
terminal.onData(text => send({text}));
terminal.onBinary(bytes => send({binary: btoa(bytes)}));
function layout() {
  if (screenElement.clientWidth < 60 || screenElement.clientHeight < 40) return;
  fit.fit();
  send({cols: terminal.cols, rows: terminal.rows});
}
new ResizeObserver(layout).observe(screenElement);
function receive(base64) {
  const data = Uint8Array.from(atob(base64), c => c.charCodeAt(0));
  return new Promise(resolve => terminal.write(data, () => resolve(true)));
}
function activate() { layout(); terminal.focus(); }
activate();
