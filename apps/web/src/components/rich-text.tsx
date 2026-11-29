import { FileIcon } from "@primer/octicons-react";
import type { ReactNode } from "react";

// `code` spans, or a bare file path such as pizza_app/main.py.
const TOKEN = /`([^`\n]+)`|((?:[\w.-]+\/)*[\w-]+\.(?:py|pyi|ts|tsx|js|jsx|mjs|json|md|toml|ya?ml|txt|cfg|ini|go|rs|java|rb|sh|css|html))(?![\w/])/g;

/** Model text with its Markdown backticks shown as quiet code chips instead of raw ` marks.
 * React escapes everything, so nothing in the text is ever treated as HTML. */
export function RichText({ text }: { text: string }) {
  const parts: ReactNode[] = [];
  let last = 0;
  for (const match of text.matchAll(TOKEN)) {
    const index = match.index ?? 0;
    if (index > last) parts.push(text.slice(last, index));
    const token = match[1] ?? match[2];
    // Full commit SHAs read like noise; show the short form GitHub uses, full value on hover.
    parts.push(/^[0-9a-f]{40}$/.test(token)
      ? <code key={index} className="inline-code" title={token}>{token.slice(0, 7)}</code>
      : <code key={index} className="inline-code">{token}</code>);
    last = index + match[0].length;
  }
  if (last < text.length) parts.push(text.slice(last));
  return <>{parts}</>;
}

/** The small Markdown subset the model writes in PR descriptions: headings, bullet lists,
 * dividers and paragraphs, with inline code. Everything is rendered as text, never as HTML. */
export function SimpleMarkdown({ text }: { text: string }) {
  const blocks: ReactNode[] = [];
  let paragraph: string[] = [];
  let list: string[] = [];
  const flush = () => {
    if (paragraph.length) blocks.push(<p key={blocks.length}><RichText text={paragraph.join(" ")} /></p>);
    if (list.length) blocks.push(<ul key={blocks.length}>{list.map((item, i) => <li key={i}><RichText text={item} /></li>)}</ul>);
    paragraph = [];
    list = [];
  };
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    const heading = /^#{1,6}\s+(.*)$/.exec(line);
    const item = /^[-*]\s+(.*)$/.exec(line);
    if (!line) flush();
    else if (/^(-{3,}|\*{3,})$/.test(line)) { flush(); blocks.push(<hr key={blocks.length} />); }
    else if (heading) { flush(); blocks.push(<h6 key={blocks.length}><RichText text={heading[1]} /></h6>); }
    else if (item) { if (paragraph.length) flush(); list.push(item[1]); }
    else { if (list.length) flush(); paragraph.push(line); }
  }
  flush();
  return <div className="markdown">{blocks}</div>;
}

/** A repository path with the folder dimmed and the file name readable at a glance. */
export function FilePath({ path }: { path: string }) {
  const slash = path.lastIndexOf("/");
  return (
    <span className="file-path">
      <FileIcon size={14} aria-hidden="true" />
      <code>{slash >= 0 && <span className="file-dir">{path.slice(0, slash + 1)}</span>}<span className="file-name">{path.slice(slash + 1)}</span></code>
    </span>
  );
}

const ACTIONS: Record<string, string> = { CREATE: "Add", MODIFY: "Modify", DELETE: "Delete", RENAME: "Rename" };

/** A small, low-contrast label for what happens to a file. */
export function ActionLabel({ action }: { action: string }) {
  return <span className={`action-label action-${action.toLowerCase()}`}>{ACTIONS[action] ?? action}</span>;
}
