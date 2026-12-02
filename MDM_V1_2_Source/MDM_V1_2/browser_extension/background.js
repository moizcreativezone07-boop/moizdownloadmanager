const sendToMDM = (url, kind = "http") => {
  const target = `mdm://add?kind=${encodeURIComponent(kind)}&url=${encodeURIComponent(url)}`;
  chrome.tabs.create({url: target, active: false}).then(tab => setTimeout(() => { if (tab.id) chrome.tabs.remove(tab.id); }, 1800)).catch(() => {});
};
chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.create({id:"mdm-link", title:"Download link with MDM", contexts:["link"]});
  chrome.contextMenus.create({id:"mdm-page", title:"Send page URL to MDM", contexts:["page"]});
});
chrome.contextMenus.onClicked.addListener((info, tab) => {
  if (info.menuItemId === "mdm-link" && info.linkUrl) sendToMDM(info.linkUrl);
  if (info.menuItemId === "mdm-page" && tab?.url) sendToMDM(tab.url, /youtube\.com\/watch|youtu\.be\//.test(tab.url) ? "youtube" : "http");
});
chrome.action.onClicked.addListener(tab => {
  if (!tab?.url) return;
  const kind = /youtube\.com\/watch|youtu\.be\//.test(tab.url) ? "youtube" : "http";
  sendToMDM(tab.url, kind);
});
// Catch direct browser downloads and hand them to MDM instead of saving twice.
chrome.downloads.onCreated.addListener(item => {
  if (!item.url || item.url.startsWith("blob:") || item.url.startsWith("data:")) return;
  chrome.downloads.cancel(item.id).then(() => sendToMDM(item.url, "http")).catch(() => {});
});
