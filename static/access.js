/* Stop API polling and return to login when the session expires. */
(() => {
  "use strict";
  const request = window.fetch.bind(window);
  let expired = false;
  window.fetch = async (input, options) => {
    const url = new URL(input instanceof Request ? input.url : input, location.href);
    const protectedApi = url.origin === location.origin && url.pathname.startsWith("/api/") && url.pathname !== "/api/access/login";
    if (protectedApi && expired) throw new Error("登录已过期，请重新登录");
    const response = await request(input, options);
    if (protectedApi && response.status === 401) {
      if (!expired) {
        expired = true;
        location.replace("/login" + location.hash);
      }
      throw new Error("登录已过期，请重新登录");
    }
    return response;
  };
})();
