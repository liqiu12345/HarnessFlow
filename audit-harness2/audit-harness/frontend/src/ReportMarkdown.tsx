import { Children, isValidElement, type ReactNode } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

const statusLabels: Record<string, [string, string]> = {
  pass: ["通过", "green"],
  passed: ["通过", "green"],
  success: ["成功", "green"],
  verified: ["已核验", "green"],
  fail: ["未通过", "red"],
  failed: ["失败", "red"],
  error: ["执行出错", "red"],
  inconclusive: ["无法判断", "amber"],
  skipped: ["未执行", "amber"],
  not_executed: ["未执行", "amber"],
  not_run: ["未运行", "gray"],
  running: ["进行中", "blue"],
  queued: ["等待执行", "blue"],
  cancelled: ["已取消", "gray"],
  unknown: ["未知", "gray"],
};
function CodeBlock({ children }: { children?: ReactNode }) {
  const child = Children.count(children) === 1 ? Children.only(children) : null;
  const text = isValidElement<{ children?: ReactNode }>(child)
    ? child.props.children
    : null;
  const lines =
    typeof text === "string" ? text.trimEnd().split("\n").length : 0;
  return lines > 12 ? (
    <details className="report-code-block">
      <summary>
        技术记录 <span>{lines} 行 · 点击展开</span>
      </summary>
      <pre>{children}</pre>
    </details>
  ) : (
    <pre>{children}</pre>
  );
}
function MarkdownBody({ content }: { content: string }) {
  return (
    <article className="markdown">
      <ReactMarkdown
        skipHtml
        remarkPlugins={[remarkGfm]}
        components={{
          a: ({ children, href }) => (
            <a href={href} target="_blank" rel="noopener noreferrer">
              {children}
            </a>
          ),
          img: () => <span className="muted">[外部图片未加载]</span>,
          table: ({ children }) => (
            <div
              className="report-table-scroll"
              role="region"
              aria-label="报告表格"
              tabIndex={0}
            >
              <table>{children}</table>
            </div>
          ),
          pre: CodeBlock,
          code: ({ children, className }) => {
            const value = typeof children === "string" ? children : "";
            const label =
              !className && !value.includes("\n") ? statusLabels[value] : null;
            return label ? (
              <code
                className={`badge report-status ${label[1]}`}
                title={`原始值：${value}`}
              >
                {label[0]}
              </code>
            ) : (
              <code className={className}>{children}</code>
            );
          },
        }}
      >
        {content}
      </ReactMarkdown>
    </article>
  );
}

export function ReportMarkdown({ content }: { content: string }) {
  const marker = "<details>\n<summary>查看完整技术证据与执行详情</summary>";
  const position = content.indexOf(marker);
  if (position < 0) return <MarkdownBody content={content} />;
  return (
    <>
      <MarkdownBody content={content.slice(0, position)} />
      <details className="report-technical-details">
        <summary>查看完整技术证据与执行详情</summary>
        <MarkdownBody
          content={content
            .slice(position + marker.length)
            .replace(/<\/details>\s*$/, "")}
        />
      </details>
    </>
  );
}
