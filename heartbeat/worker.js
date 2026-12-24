/**
 * Cloudflare Worker — Heartbeat رایگان برای بیدار نگه داشتن Space
 *
 * این Worker هر ۱۰–۱۵ دقیقه یک بار (از طریق Cron Trigger در wrangler.toml)
 * یک GET به نشانی /counter می‌زند تا کانتینر HF Space به خواب نرود
 * (ساعت ۴۸ ساعته خواب با هر درخواست ورودی ریست می‌شود).
 *
 * متغیر محیطی: SPACE_URL  — مثال: https://user-space.hf.space
 */

export default {
  async scheduled(event, env, ctx) {
    const base = (env.SPACE_URL || "").replace(/\/+$/, "");
    const url = `${base}/counter`;
    try {
      const res = await fetch(url, { method: "GET", redirect: "follow" });
      console.log(`[heartbeat] ${url} -> ${res.status}`);
    } catch (e) {
      console.error(`[heartbeat] خطا: ${e.message}`);
    }
  },

  // اجرای دستی برای تست (wrangler dev)
  async fetch(request, env, ctx) {
    const base = (env.SPACE_URL || "").replace(/\/+$/, "");
    const url = `${base}/counter`;
    const res = await fetch(url, { method: "GET" });
    return new Response(`Heartbeat -> ${url} : ${res.status}`, { status: 200 });
  },
};
