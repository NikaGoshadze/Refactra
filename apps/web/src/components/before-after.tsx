"use client";

import { useState, type CSSProperties } from "react";
import { CheckCircleFillIcon } from "@primer/octicons-react";

// A made-up refactor, labeled as an example, so the public page shows no real repository.
const BEFORE = [
  "def total(cart, member):",
  "    total = 0",
  "    for item in cart:",
  "        if member:",
  "            if item.price > 100:",
  "                total += item.price * 0.8",
  "            else:",
  "                total += item.price * 0.9",
  "        else:",
  "            total += item.price",
  "    return total",
];
const AFTER = [
  "def total(cart, member):",
  "    return sum(price(i, member) for i in cart)",
  "",
  "def price(item, member):",
  "    if not member:",
  "        return item.price",
  "    rate = 0.8 if item.price > 100 else 0.9",
  "    return item.price * rate",
];
const RESULTS = ["Plan approved", "6 checks passed in the sandbox", "Draft pull request ready"];

function Code({ lines, changed, tone }: { lines: string[]; changed: (index: number) => boolean; tone: "del" | "add" }) {
  return <pre className="wipe-code">
    {lines.map((line, index) => <span key={index} className={changed(index) ? `wipe-line wipe-${tone}` : "wipe-line"}>{line || " "}</span>)}
  </pre>;
}

// The "after" version wipes across the "before" once (CSS, so it also runs before hydration and
// stops for reduced motion), then the results appear. Moving the range input takes over the split.
export function BeforeAfter() {
  const [split, setSplit] = useState<number | null>(null);
  const style = split === null ? undefined : ({ "--split": `${split}%` } as CSSProperties);
  return (
    <figure className={split === null ? "wipe wipe-playing" : "wipe"} aria-label="Example refactor, before and after">
      <div className="wipe-file">
        <span className="wipe-path">checkout.py</span>
        <span>Example · drag to compare</span>
      </div>
      <div className="wipe-stage" style={style}>
        <div className="wipe-layer">
          <span className="wipe-tag wipe-tag-before">Before</span>
          <Code lines={BEFORE} changed={(index) => index >= 3 && index <= 9} tone="del" />
        </div>
        <div className="wipe-layer wipe-after">
          <span className="wipe-tag wipe-tag-after">After</span>
          <Code lines={AFTER} changed={(index) => index !== 0 && index !== 2} tone="add" />
        </div>
        <span className="wipe-handle" aria-hidden="true" />
        <input
          className="wipe-range" type="range" min={0} max={100} step={1} value={split ?? 0}
          aria-label="Compare before and after"
          aria-valuetext={`${100 - (split ?? 0)}% of the after version shown`}
          onChange={(event) => setSplit(Number(event.target.value))}
        />
      </div>
      <figcaption className="wipe-results">
        {RESULTS.map((result) => <span key={result}><CheckCircleFillIcon size={14} aria-hidden="true" />{result}</span>)}
      </figcaption>
    </figure>
  );
}
