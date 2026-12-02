(() => {
  if (window.top !== window) return;
  const add = () => {
    if (document.getElementById("mdm-youtube-download")) return;
    const target = document.querySelector("#top-level-buttons-computed") || document.querySelector("#actions-inner");
    if (!target) return;
    const button = document.createElement("button");
    button.id = "mdm-youtube-download";
    button.textContent = "↓ Download with MDM";
    button.style.cssText = "margin:0 8px;padding:10px 16px;border:0;border-radius:22px;background:#d91f45;color:white;font-weight:700;cursor:pointer;font:600 13px Arial";
    button.addEventListener("click", () => {
      const url = location.href;
      const protocol = `mdm://add?kind=youtube&url=${encodeURIComponent(url)}`;
      window.location.href = protocol;
    });
    target.prepend(button);
  };
  new MutationObserver(add).observe(document.documentElement,{childList:true,subtree:true});
  setTimeout(add,1200);
})();
