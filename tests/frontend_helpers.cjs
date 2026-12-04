// Small DOM fixtures shared by renderer tests; create fresh nodes for each call.
function createElement(tag) {
  return {tag, children: [], style: {}, append(...items) { this.children.push(...items); }};
}

function flatten(node) {
  return [node, ...node.children.flatMap(flatten)];
}

module.exports = {createElement, flatten};
