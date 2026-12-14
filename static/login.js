(() => {
  'use strict';
  if (location.protocol !== 'https:' && !['localhost', '127.0.0.1', '[::1]'].includes(location.hostname)) {
    location.replace('https://' + location.host + '/login');
    return;
  }
  const form = document.getElementById('loginForm');
  const password = document.getElementById('password');
  const reveal = document.getElementById('revealPassword');
  const submit = document.getElementById('submitLogin');
  const message = document.getElementById('message');
  submit.disabled = false;
  reveal.addEventListener('click', () => {
    const visible = password.type === 'password';
    password.type = visible ? 'text' : 'password';
    reveal.textContent = visible ? '隐藏' : '显示';
    reveal.setAttribute('aria-pressed', String(visible));
  });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (submit.disabled) return;
    submit.disabled = true;
    submit.textContent = '正在登录…';
    message.textContent = '';
    try {
      const response = await fetch('/api/access/login', {
        method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({username: form.elements.username.value, password: password.value})
      });
      const result = await response.json();
      if (!response.ok || result.ok !== true) throw new Error(result.error || '登录未成功，请重试');
      // Confirm the browser actually accepted the cookie before leaving the form.
      const check = await fetch('/api/access/session', {credentials: 'same-origin', cache: 'no-store'});
      if (!check.ok) throw new Error('浏览器未保存登录状态，请允许此网站使用 Cookie 后重试');
      password.value = '';
      location.replace('/' + location.hash);
    } catch (error) {
      message.textContent = error instanceof TypeError ? '网络连接中断，请检查网络后重试' : error.message;
      submit.disabled = false;
      submit.textContent = '登录';
    }
  });
})();
