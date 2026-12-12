/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import sanitizeHtml from "sanitize-html";
import type { PDFDocumentProxy, RenderTask } from "pdfjs-dist";
// Vite resolves ?url imports to the emitted asset URL.
// oxlint-disable-next-line import/default
import workerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import { useTranslation } from "@plane/i18n";
import type { TRequirementVersion } from "@/services/requirement.service";

type Props = { version: TRequirementVersion; base: string; onClose: () => void };
type DocumentContent = { type: "text" | "markdown" | "html"; value: string } | { type: "pdf"; bytes: Uint8Array };

function safeWordHtml(html: string) {
  return sanitizeHtml(html, {
    allowedTags: [
      "p",
      "br",
      "strong",
      "em",
      "s",
      "sup",
      "sub",
      "h1",
      "h2",
      "h3",
      "h4",
      "h5",
      "h6",
      "ul",
      "ol",
      "li",
      "table",
      "thead",
      "tbody",
      "tr",
      "th",
      "td",
      "img",
    ],
    allowedAttributes: { img: ["src", "alt"], td: ["colspan", "rowspan"], th: ["colspan", "rowspan"] },
    allowedSchemesByTag: { img: ["data"] },
    transformTags: {
      img: (tagName, attributes): { tagName: string; attribs: Record<string, string> } => {
        if (/^data:image\/(?:png|jpeg|gif|webp);base64,[a-z0-9+/=]+$/i.test(attributes.src || "")) {
          return { tagName, attribs: { src: attributes.src, alt: attributes.alt || "" } };
        }
        return { tagName: "span", attribs: {} };
      },
    },
  });
}

export default function DocumentDrawer({ version, base, onClose }: Props) {
  const { t } = useTranslation();
  const closeButton = useRef<HTMLButtonElement>(null);
  const [content, setContent] = useState<DocumentContent>();
  const [error, setError] = useState(false);
  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    closeButton.current?.focus({ preventScroll: true });
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", handleKey);
    return () => {
      window.removeEventListener("keydown", handleKey);
      previous?.focus({ preventScroll: true });
    };
  }, [onClose]);
  useEffect(() => {
    const controller = new AbortController();
    let mounted = true;
    setContent(undefined);
    setError(false);
    const load = async () => {
      const response = await fetch(`${base}${version.id}/preview/`, {
        credentials: "include",
        signal: controller.signal,
      });
      if (!response.ok) throw new Error("preview_unavailable");
      const bytes = await response.arrayBuffer();
      const extension = version.filename.split(".").pop()?.toLowerCase();
      if (extension === "pdf") return { type: "pdf", bytes: new Uint8Array(bytes) } as const;
      if (extension === "docx") {
        const mammoth = await import("mammoth");
        const result = await mammoth.convertToHtml(
          { arrayBuffer: bytes },
          {
            externalFileAccess: false,
            includeEmbeddedStyleMap: false,
            styleMap: ["p[style-name='Title'] => h1:fresh", "p[style-name='Subtitle'] => h2:fresh"],
          }
        );
        return { type: "html", value: safeWordHtml(result.value) } as const;
      }
      if (extension === "txt" || extension === "md") {
        const value = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
        return { type: extension === "md" ? "markdown" : "text", value } as const;
      }
      throw new Error("preview_unavailable");
    };
    void load()
      .then((result) => {
        if (mounted) setContent(result);
        return result;
      })
      .catch(() => {
        if (mounted) setError(true);
      });
    return () => {
      mounted = false;
      controller.abort();
    };
  }, [base, version.id, version.filename]);

  return (
    <aside
      role="dialog"
      aria-label={version.filename}
      className="shadow-xl fixed inset-y-0 right-0 z-50 flex w-full flex-col border-l border-subtle bg-surface-1 sm:w-[min(900px,75vw)]"
    >
      <header className="flex shrink-0 items-center gap-3 border-b border-subtle px-4 py-3">
        <div className="min-w-0 flex-1">
          <h2 className="text-sm truncate font-semibold">{version.filename}</h2>
          <p className="font-mono text-xs truncate text-tertiary">SHA-256 {version.sha256}</p>
        </div>
        <a
          className="text-sm rounded-md border border-subtle px-3 py-2 font-medium hover:bg-layer-2"
          href={`${base}${version.id}/download/`}
        >
          {t("page_navigation_pane.tabs.assets.download_button")}
        </a>
        <button
          ref={closeButton}
          type="button"
          className="text-sm rounded-md border border-subtle px-3 py-2 font-medium hover:bg-layer-2"
          onClick={onClose}
        >
          {t("close")}
        </button>
      </header>
      <p className="text-xs shrink-0 border-b border-subtle px-4 py-2 text-secondary">
        {t("requirements.clarifications.preview_note")}
      </p>
      <div className="min-h-0 flex-1 overflow-auto bg-layer-2 p-4 sm:p-8">
        {error ? (
          <p role="alert" className="text-sm rounded-lg bg-surface-1 p-4 text-secondary">
            {t("requirements.clarifications.preview_unavailable")}
          </p>
        ) : !content ? (
          <p className="text-sm text-secondary" role="status">
            {t("common.processing")}
          </p>
        ) : content.type === "pdf" ? (
          <PdfDocument bytes={content.bytes} />
        ) : content.type === "text" ? (
          <pre className="text-sm shadow-sm mx-auto max-w-3xl rounded-lg bg-surface-1 p-6 break-words whitespace-pre-wrap text-primary">
            {content.value}
          </pre>
        ) : content.type === "markdown" ? (
          <article className="shadow-sm mx-auto max-w-3xl rounded-lg bg-surface-1 p-6 break-words text-primary prose">
            <ReactMarkdown components={{ img: () => null, a: ({ children }) => <span>{children}</span> }}>
              {content.value}
            </ReactMarkdown>
          </article>
        ) : (
          <article
            className="shadow-sm mx-auto max-w-3xl rounded-lg bg-surface-1 p-6 break-words text-primary prose [&_table]:w-full [&_td]:border [&_td]:border-subtle [&_td]:p-2 [&_th]:border [&_th]:border-subtle [&_th]:p-2"
            dangerouslySetInnerHTML={{ __html: content.value }}
          />
        )}
      </div>
    </aside>
  );
}

function PdfDocument({ bytes }: { bytes: Uint8Array }) {
  const { t } = useTranslation();
  const [pdf, setPdf] = useState<PDFDocumentProxy>();
  const [error, setError] = useState("");
  useEffect(() => {
    let disposed = false;
    let documentProxy: PDFDocumentProxy | undefined;
    const load = async () => {
      const library = await import("pdfjs-dist");
      library.GlobalWorkerOptions.workerSrc = workerUrl;
      const task = library.getDocument({
        data: bytes,
        isEvalSupported: false,
        enableXfa: false,
        useWorkerFetch: false,
        stopAtErrors: true,
      });
      documentProxy = await task.promise;
      if (documentProxy.numPages > 200) {
        setError("limit");
        await documentProxy.destroy();
        return;
      }
      if (!disposed) setPdf(documentProxy);
      else await documentProxy.destroy();
    };
    void load().catch(() => {
      if (!disposed) setError("unavailable");
    });
    return () => {
      disposed = true;
      if (documentProxy) void documentProxy.destroy();
    };
  }, [bytes]);
  if (error)
    return (
      <p role="alert" className="text-sm text-secondary">
        {t(
          error === "limit"
            ? "requirements.clarifications.preview_limit"
            : "requirements.clarifications.preview_unavailable"
        )}
      </p>
    );
  if (!pdf)
    return (
      <p role="status" className="text-sm text-secondary">
        {t("common.processing")}
      </p>
    );
  return (
    <div className="mx-auto flex max-w-3xl flex-col gap-4">
      {Array.from({ length: pdf.numPages }, (_, index) => (
        <PdfPage key={index + 1} pdf={pdf} number={index + 1} />
      ))}
    </div>
  );
}

function PdfPage({ pdf, number }: { pdf: PDFDocumentProxy; number: number }) {
  const holder = useRef<HTMLDivElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const [visible, setVisible] = useState(false);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!holder.current) return;
    const observer = new IntersectionObserver(
      ([entry]) => {
        if (entry.isIntersecting) setVisible(true);
      },
      { rootMargin: "600px" }
    );
    observer.observe(holder.current);
    return () => observer.disconnect();
  }, []);
  useEffect(() => {
    if (!visible || !canvas.current) return;
    let cancelled = false;
    let task: RenderTask | undefined;
    void pdf
      .getPage(number)
      .then((page) => {
        if (cancelled || !canvas.current) return;
        const viewport = page.getViewport({ scale: 1.4 });
        const target = canvas.current;
        const context = target.getContext("2d");
        if (!context) throw new Error("canvas_unavailable");
        target.width = viewport.width;
        target.height = viewport.height;
        task = page.render({ canvas: target, canvasContext: context, viewport, background: "white" });
        return task.promise;
      })
      .catch(() => {
        if (!cancelled) setFailed(true);
      });
    return () => {
      cancelled = true;
      task?.cancel();
    };
  }, [visible, pdf, number]);
  return (
    <div ref={holder} className="shadow-sm min-h-96 overflow-hidden bg-white" aria-label={`PDF ${number}`}>
      {failed ? <span>PDF {number}</span> : <canvas ref={canvas} className="h-auto w-full" />}
    </div>
  );
}
