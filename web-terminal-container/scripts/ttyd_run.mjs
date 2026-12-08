const fs = await import("node:fs/promises");
const os = await import("node:os");
const path = await import("node:path");

const reqPath = path.join(os.tmpdir(), "ttyd_req.json");
const rawReq = await fs.readFile(reqPath, "utf8");
const req = JSON.parse(rawReq.replace(/^\uFEFF/, ""));

const spaceId = req.spaceId;
const pageLabel = req.pageLabel || "p2";
const timeoutMs = Number(req.timeoutMs ?? 60000);
const tailLines = Number(req.tailLines ?? 120);
const interpreter = req.interpreter || "bash";
const outFile = req.outFile || null;

if (spaceId === undefined || spaceId === null) {
  throw new Error(`Missing required "spaceId" in ${reqPath}`);
}

let payloadCmd = "";
if (req.cmdFile) {
  const scriptRaw = await fs.readFile(req.cmdFile, "utf8");
  const normalized = scriptRaw.replace(/^\uFEFF/, "").replace(/\r\n/g, "\n");
  const b64 = Buffer.from(normalized, "utf8").toString("base64");
  const tmpRemote = `/tmp/ttyd_job_${Date.now()}.sh`;
  payloadCmd = `printf '%s' '${b64}' | base64 -d > ${tmpRemote} && ${interpreter} ${tmpRemote}; __sub_rc=$?; rm -f ${tmpRemote}; (exit $__sub_rc)`;
} else if (typeof req.cmd === "string" && req.cmd.length > 0) {
  const needsB64 = Boolean(req.useBase64) || /[\r\n]/.test(req.cmd);
  if (needsB64) {
    const normalized = req.cmd.replace(/^\uFEFF/, "").replace(/\r\n/g, "\n");
    const b64 = Buffer.from(normalized, "utf8").toString("base64");
    const tmpRemote = `/tmp/ttyd_job_${Date.now()}.sh`;
    payloadCmd = `printf '%s' '${b64}' | base64 -d > ${tmpRemote} && ${interpreter} ${tmpRemote}; __sub_rc=$?; rm -f ${tmpRemote}; (exit $__sub_rc)`;
  } else {
    payloadCmd = req.cmd;
  }
} else {
  throw new Error(`Either "cmd" or "cmdFile" must be set in ${reqPath}`);
}

const task = await taskSpace(spaceId);
const page = task.page(pageLabel);

const id = `${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`;
const startMark = `__TTYD_${id}_START__`;
const endPrefix = `__TTYD_${id}_END_`;

const startLine = await page.evaluate(() => {
  const t = window.term;
  if (!t || !t.buffer || !t.buffer.active) {
    throw new Error("window.term.buffer.active is not available on this page");
  }
  return Math.max(0, t.buffer.active.length - 5);
});

// Use printf %s/%d formatting so bash command echo never matches the literal sentinels.
const wrappedCmd =
  `printf '\\n__TTYD_%s_START__\\n' '${id}'; ` +
  `( ${payloadCmd} ); __ttyd_rc=$?; ` +
  `printf '\\n__TTYD_%s_END_%d__\\n' '${id}' "$__ttyd_rc"`;

await page.click('css:textarea[aria-label="Terminal input"]', {
  label: "focus ttyd terminal",
});
await page.keyboard.insertText(wrappedCmd);
await page.keyboard.press("Enter");

await page.waitForFunction(
  ({ fromLine, prefix }) => {
    const buf = window.term?.buffer?.active;
    if (!buf) return false;
    const endRe = new RegExp(`^${prefix}(\\d+)__$`);
    for (let i = Math.min(fromLine, buf.length); i < buf.length; i++) {
      const l = buf.getLine(i);
      if (l && endRe.test(l.translateToString(true).trim())) {
        return true;
      }
    }
    return false;
  },
  { fromLine: startLine, prefix: endPrefix },
  { timeout: timeoutMs },
);

const result = await page.evaluate(
  ({ fromLine, sMark, prefix }) => {
    const buf = window.term.buffer.active;
    const endRe = new RegExp(`^${prefix}(\\d+)__$`);
    const lines = [];
    for (let i = Math.min(fromLine, buf.length); i < buf.length; i++) {
      const l = buf.getLine(i);
      if (!l) continue;
      const text = l.translateToString(true);
      if (l.isWrapped && lines.length > 0) {
        lines[lines.length - 1] += text;
      } else {
        lines.push(text);
      }
    }
    let sIdx = -1;
    let eIdx = -1;
    let exitCode = null;
    for (let i = 0; i < lines.length; i++) {
      const trimmed = lines[i].trim();
      if (sIdx === -1 && trimmed === sMark) {
        sIdx = i;
      } else if (sIdx !== -1) {
        const m = trimmed.match(endRe);
        if (m) {
          eIdx = i;
          exitCode = Number(m[1]);
          break;
        }
      }
    }
    const body = sIdx !== -1 && eIdx !== -1 ? lines.slice(sIdx + 1, eIdx) : lines;
    while (body.length > 0 && body[body.length - 1] === "") body.pop();
    return { exitCode, body };
  },
  { fromLine: startLine, sMark: startMark, prefix: endPrefix },
);

const fullText = result.body.join("\n");
if (outFile) {
  await fs.mkdir(path.dirname(outFile), { recursive: true });
  await fs.writeFile(outFile, fullText, "utf8");
}

const totalLines = result.body.length;
const truncated = totalLines > tailLines;
const displayOutput = truncated
  ? result.body.slice(-tailLines).join("\n")
  : fullText;

console.log(
  JSON.stringify(
    {
      exitCode: result.exitCode,
      totalLines,
      truncated,
      outFile,
    },
    null,
    2,
  ),
);
console.log("---OUTPUT---");
console.log(displayOutput);
