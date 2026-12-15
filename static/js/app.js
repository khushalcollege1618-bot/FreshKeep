document.addEventListener("DOMContentLoaded",()=>{
 const search=document.getElementById("searchProducts"),category=document.getElementById("categoryFilter"),sort=document.getElementById("sortProducts"),grid=document.getElementById("productGrid"),noMatches=document.getElementById("noMatches");
 function updateGrid(){if(!grid)return;const cards=[...grid.querySelectorAll(".product-card")],term=(search?.value||"").toLowerCase().trim(),cat=category?.value||"";
 cards.forEach(c=>c.hidden=!(c.dataset.name.includes(term)&&(!cat||c.dataset.category===cat)));
 const visible=cards.filter(c=>!c.hidden),mode=sort?.value||"expiry";
 visible.sort((a,b)=>mode==="name"?a.dataset.name.localeCompare(b.dataset.name):mode==="newest"?b.dataset.created.localeCompare(a.dataset.created):a.dataset.expiry.localeCompare(b.dataset.expiry));
 visible.forEach(c=>grid.appendChild(c));if(noMatches)noMatches.hidden=visible.length>0;}
 [search,category,sort].forEach(e=>e?.addEventListener("input",updateGrid));[category,sort].forEach(e=>e?.addEventListener("change",updateGrid));
 const input=document.getElementById("productImage"),preview=document.getElementById("imagePreview"),img=document.getElementById("previewImg"),filename=document.getElementById("fileName"),scan=document.getElementById("scanButton"),status=document.getElementById("scanStatus"),ocr=document.getElementById("ocrText");
 input?.addEventListener("change",()=>{const f=input.files?.[0];if(!f)return;preview.hidden=false;img.src=URL.createObjectURL(f);filename.textContent=f.name;status.textContent="";});
 scan?.addEventListener("click",async()=>{const f=input?.files?.[0];if(!f){status.textContent="Capture or select an image first.";status.classList.add("error");return;}
 const fd=new FormData();fd.append("image",f);scan.disabled=true;scan.textContent="Scanning...";status.classList.remove("error");status.textContent="Uploading image and reading text...";
 try{const r=await fetch("/api/scan",{method:"POST",body:fd}),data=await r.json();if(!r.ok)throw Error(data.error||"Scan failed");ocr.value=data.ocr_text||"";const x=data.fields||{},set=(id,v)=>{const e=document.getElementById(id);if(e&&v)e.value=v;};
 set("mfgDate",x.manufacturing_date);set("printedExpiry",x.printed_expiry_date);set("bbValue",x.best_before_value);set("bbUnit",x.best_before_unit);
 if(x.calculated_expiry_date){set("finalExpiry",x.calculated_expiry_date);document.getElementById("calculatedDate").textContent=x.calculated_expiry_date;document.getElementById("calculationBox").hidden=false;}
 status.textContent="Text extracted. Check all suggested dates before saving.";
 }catch(e){status.textContent=e.message;status.classList.add("error");}finally{scan.disabled=false;scan.textContent="Scan image and extract text";}});
});
