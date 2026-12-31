export const canRefresh = true;

export class ApiError extends Error {
  constructor(message, status = 0, body = null) {
    super(message);
    this.status = status;
    this.body = body;
  }
}

async function request(path, options) {
  let response;
  try {
    response = await fetch(path, options);
  } catch (error) {
    if (error.name === "AbortError") throw error;
    throw new ApiError("The tool's local server does not answer. Check that app.py is still running.");
  }
  let body = null;
  try {
    body = await response.json();
  } catch (error) {
    if (error.name === "AbortError") throw error;
    throw new ApiError("The local server sent an answer this page cannot read.", response.status);
  }
  if (!response.ok) {
    throw new ApiError(body?.error || `The local server answered with an error (${response.status}).`,
      response.status, body);
  }
  return body;
}

export const get = (path, signal) => request(path, { signal });
export const post = (path) => request(path, { method: "POST" });
