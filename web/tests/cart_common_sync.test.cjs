const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {webcrypto} = require("node:crypto");
const {test} = require("node:test");
const vm = require("node:vm");
const source = readFileSync(join(__dirname, "../static/cart_common.js"), "utf8");

function syncPage() {
  const listeners = new Map(), channelListeners = new Set();
  const window = {
    addEventListener(type, handler) {
      if (!listeners.has(type)) listeners.set(type, new Set());
      listeners.get(type).add(handler);
    },
    removeEventListener(type, handler) {listeners.get(type)?.delete(handler);},
  };
  class Channel {
    addEventListener(_type, handler) {channelListeners.add(handler);}
    removeEventListener(_type, handler) {channelListeners.delete(handler);}
  }
  const context = vm.createContext({window, document: {body: {dataset: {}}, cookie: ""},
    crypto: webcrypto, BroadcastChannel: Channel});
  vm.runInContext(source, context);
  return {api: window.Deskroom,
    emit(message, transport) {
      const handlers = transport === "channel" ? channelListeners : listeners.get("storage");
      const event = transport === "channel" ? {data: message} : {key: window.Deskroom.SYNC_KEY, newValue: JSON.stringify(message)};
      for (const handler of handlers) handler(event);
    },
  };
}

test("첫 구독자가 무시한 행동 깨우기도 후속 구독자가 받고 두 전송 경로는 한 번만 처리한다", () => {
  const page = syncPage();
  let cart = 0, behavior = 0;
  page.api.subscribeSync(message => {if (message.type === "cart:action") cart++;});
  const unsubscribe = page.api.subscribeSync(message => {if (message.type === "behavior:wake") behavior++;});
  const wake = {type: "behavior:wake", msgId: "wake-1"};
  page.emit(wake, "channel"); page.emit(wake, "storage");
  assert.equal(behavior, 1); assert.equal(cart, 0);
  const action = {type: "cart:action", msgId: "cart-1"};
  page.emit(action, "storage"); page.emit(action, "channel");
  assert.equal(cart, 1); assert.equal(behavior, 1);
  unsubscribe();
  page.emit({type: "behavior:wake", msgId: "wake-2"}, "channel");
  assert.equal(behavior, 1);
});
