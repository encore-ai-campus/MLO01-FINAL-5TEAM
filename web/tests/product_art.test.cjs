const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");

const source = readFileSync(join(__dirname, "../static/product-art.js"), "utf8");

function element() {
  const classes = new Set();
  return {
    classList: { add: (...names) => names.forEach(name => classes.add(name)), contains: name => classes.has(name) },
    dataset: {}, children: [], style: { setProperty() {} },
    append(...nodes) { this.children.push(...nodes); },
    setAttribute(key, value) { this[key] = value; },
    querySelector() { return null; },
  };
}

function card(id, price, title = "Samsung 블랙 스마트폰") {
  const thumbnail = element();
  const link = {
    dataset: { brand: "samsung" }, pathname: "/store/products/" + id + "/",
    matches: selector => selector === "a", closest: () => true,
    parentElement: { querySelector: () => ({ textContent: price }) },
    querySelector: selector => ({ textContent: selector.includes(".shelf-card-category") ? "스마트폰" : title }),
  };
  thumbnail.parentElement = link;
  return { thumbnail, link, title };
}

function setup() {
  let notify;
  const list = {
    cards: [],
    querySelectorAll(selector) {
      if (selector === ".shelf-card-name") return this.cards.map(row => ({ textContent: row.title }));
      if (selector === ".category-thumbnail:not(.lp-art)") {
        return this.cards.map(row => row.thumbnail).filter(node => !node.classList.contains("lp-art"));
      }
      return [];
    },
  };
  class MutationObserver {
    constructor(callback) { notify = () => callback([{ target: list }]); }
    observe(node, options) {
      assert.equal(node, list);
      assert.equal(options.childList, true);
      assert.ok(!options.subtree);
    }
  }
  const document = {
    body: element(), getElementById: () => null, querySelector: () => null,
    createElement: element, createElementNS: element,
    querySelectorAll: selector => selector.includes("[data-shelf-items]") ? [list] : [],
  };
  document.body.classList.add("picks-home");
  vm.runInNewContext(source, { document, MutationObserver });
  return (...cards) => { list.cards = cards; notify(); };
}

test("비동기 추천과 목록 복원 때 카드마다 그림을 한 번만 그리고 원래 링크를 유지한다", () => {
  const render = setup();
  const first = card("1004856", "$128.42");
  const second = card("1004767", "$242.63");
  render(first, second);
  render(first, second);
  for (const row of [first, second]) {
    const { thumbnail, link } = row;
    assert.equal(thumbnail.parentElement, link);
    assert.equal(thumbnail.children.length, 2);
    assert.equal(thumbnail.children[1].className, "lp-stage");
    assert.equal(thumbnail["aria-hidden"], "true");
  }
  assert.equal(first.thumbnail.children[0].children[1].textContent, "$100대");
  assert.equal(second.thumbnail.children[0].children[1].textContent, "$200대");
  const restored = card("1004856", "$128.42");
  render(restored);
  assert.equal(restored.thumbnail.children[0].children[1].textContent, "블랙");
});

test("상품명은 텍스트로만 표시하고 SVG 마크업에 넣지 않는다", () => {
  const row = card("1004856", "$128.42", "Samsung <em>표시</em> 스마트폰");
  setup()(row);
  const [caption, stage] = row.thumbnail.children;
  assert.equal(caption.children[1].textContent, "<em>표시</em>");
  const svg = stage.children[0].children[0];
  assert.match(svg.innerHTML, /<defs>/);
  assert.doesNotMatch(svg.innerHTML, /<em>|표시/);
});
