import { createReadStream, statSync } from "node:fs";
import { createServer, request as httpRequest } from "node:http";
import { extname, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";

const WEB_ROOT = resolve(fileURLToPath(new URL(".", import.meta.url)));
const API_BASE_URL = (process.env.API_BASE_URL ?? "http://54.116.144.177:8000").replace(/\/+$/, "");
const PORT = Number.parseInt(process.env.PORT ?? "3000", 10);
const HOST = process.env.HOST ?? "0.0.0.0";

const MIME_TYPES = {
  ".css": "text/css; charset=utf-8",
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
};

function sendJson(response, status, body) {
  response.writeHead(status, { "Content-Type": "application/json; charset=utf-8" });
  response.end(JSON.stringify(body));
}

function serveStatic(request, response, pathname) {
  let decodedPath;
  try {
    decodedPath = decodeURIComponent(pathname);
  } catch {
    sendJson(response, 400, { detail: "잘못된 URL입니다." });
    return;
  }

  const relativePath = decodedPath === "/" ? "index.html" : decodedPath.replace(/^\/+/, "");
  const filePath = resolve(WEB_ROOT, relativePath);
  if (filePath !== WEB_ROOT && !filePath.startsWith(WEB_ROOT + sep)) {
    sendJson(response, 403, { detail: "접근할 수 없는 경로입니다." });
    return;
  }

  let fileInfo;
  try {
    fileInfo = statSync(filePath);
  } catch {
    sendJson(response, 404, { detail: "파일을 찾을 수 없습니다." });
    return;
  }
  if (!fileInfo.isFile()) {
    sendJson(response, 404, { detail: "파일을 찾을 수 없습니다." });
    return;
  }

  response.writeHead(200, {
    "Content-Type": MIME_TYPES[extname(filePath).toLowerCase()] ?? "application/octet-stream",
    "Content-Length": fileInfo.size,
    "Cache-Control": "no-cache",
  });
  if (request.method === "HEAD") response.end();
  else createReadStream(filePath).pipe(response);
}

function proxyApi(request, response, requestUrl) {
  const target = new URL(requestUrl, API_BASE_URL);
  const headers = { ...request.headers };
  delete headers.host;
  delete headers.connection;

  const upstreamRequest = httpRequest(target, { method: request.method, headers }, upstreamResponse => {
    const responseHeaders = { ...upstreamResponse.headers };
    delete responseHeaders.connection;
    response.writeHead(upstreamResponse.statusCode ?? 502, responseHeaders);
    upstreamResponse.pipe(response);
  });

  upstreamRequest.on("error", error => {
    console.error(`API proxy error: ${error.message}`);
    if (!response.headersSent) {
      sendJson(response, 502, {
        detail: `백엔드 API에 연결할 수 없습니다. ${API_BASE_URL}에서 Python API가 실행 중인지 확인해주세요.`,
      });
    } else {
      response.destroy(error);
    }
  });

  request.pipe(upstreamRequest);
}

const server = createServer((request, response) => {
  let parsedUrl;
  try {
    parsedUrl = new URL(request.url ?? "/", `http://${request.headers.host ?? "localhost"}`);
  } catch {
    sendJson(response, 400, { detail: "잘못된 URL입니다." });
    return;
  }

  const isApiRequest = /^\/(?:options|diagnose|chat|sessions|conversations)(?:\/|$)/.test(parsedUrl.pathname);
  if (isApiRequest) {
    proxyApi(request, response, `${parsedUrl.pathname}${parsedUrl.search}`);
    return;
  }

  if (request.method !== "GET" && request.method !== "HEAD") {
    sendJson(response, 405, { detail: "이 경로에서는 GET과 HEAD 요청만 지원합니다." });
    return;
  }
  serveStatic(request, response, parsedUrl.pathname);
});

server.listen(PORT, HOST, () => {
  console.log(`Frontend: http://localhost:${PORT}`);
  console.log(`Python API: ${API_BASE_URL}`);
});
