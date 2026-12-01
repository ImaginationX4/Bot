import React from "react";

export function memberPattern(people) {
  return people.map(p => p.name).sort((a, b) => b.length - a.length)
    .map(name => name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|");
}

export function Formatted({ text, names }) {
  const pattern = new RegExp("(@(?:" + names + ")(?![\\p{L}\\p{N}_]))", "giu");
  const mentions = value => value.split(pattern).map((part, i) => i % 2 ? <mark key={i}>{part}</mark> : part);
  function inline(value) {
    return value.split(/(`[^`\n]+`|\*\*[^*\n]+\*\*)/g).map((part, i) => {
      if (i % 2 && part.startsWith("`")) return <code key={i}>{part.slice(1, -1)}</code>;
      if (i % 2) return <strong key={i}>{mentions(part.slice(2, -2))}</strong>;
      return <React.Fragment key={i}>{mentions(part)}</React.Fragment>;
    });
  }
  return <div className="formatted">{text.split("```").map((part, i) => i % 2
    ? <pre key={i}><code>{part.replace(/^[\w.+#-]*\r?\n/, "").replace(/\r?\n$/, "")}</code></pre>
    : <React.Fragment key={i}>{inline(part)}</React.Fragment>)}</div>;
}
