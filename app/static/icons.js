const paths={
 newChat:'M4 16a9 9 0 1 1 4 4l-5 1 1-5M12 8v8M8 12h8',
 send:'M12 20V4m-7 7 7-7 7 7',
 home:'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
 cases:'M2 7V5q0-1 2-1h5l3 3h8q2 0 2 2v9q0 2-2 2H4q-2 0-2-2V7h10',
 laws:'M12 6Q7 3 2 5v14q5-2 10 1 5-3 10-1V5q-5-2-10 1v14',
 library:'M4 4h6v16H4zM4 8h6M4 16h6M13 5l5-1 3 15-5 1z',
 panel:'M5 3h14q2 0 2 2v14q0 2-2 2H5q-2 0-2-2V5q0-2 2-2M9 3v18',
 help:'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0M9 9a3 3 0 1 1 5 2l-2 2v1m0 3h.01',
 settings:'M4 6h5m4 0h7M4 12h10m4 0h2M4 18h2m4 0h10M9 4h4v4H9zM14 10h4v4h-4zM6 16h4v4H6z',
 lock:'M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3m-4 5v2',
 up:'M5 12h14m-6-6 6 6-6 6',
 arrow:'M6 18 18 6M6 6h12v12',
 close:'M6 6l12 12M18 6 6 18',plus:'M5 12h14M12 5v14',
 doc:'M5 3h10l4 4v14H5zM14 3v5h5M9 12h6m-6 4h4',
 search:'M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0M15 15l6 6',
 phone:'M7 2h10q2 0 2 2v16q0 2-2 2H7q-2 0-2-2V4q0-2 2-2M10 18h4',
 wallet:'M20 9V6H4q-2 0-2 2v10q0 2 2 2h16v-5M3 6l14-4v4m-1 4h6v5h-6q-4-2.5 0-5M17 12.5h.2',
 parcel:'M3 7l9-5 9 5v10l-9 5-9-5V7l9 5 9-5M12 12v10M7 5l9 5v4',
 store:'M3 10l2-7h14l2 7q-2 5-6 1-3 4-6 0-4 4-6-1M5 13v8h14v-8M10 21v-5h4v5',
 clock:'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0M12 6v6l4 2',
 check:'m4 12 5 5L20 6',down:'m6 9 6 6 6-6',
 shield:'M12 2 3 6v5q0 7 9 11 9-4 9-11V6zM8 12l3 3 5-6',
};
function icon(name){
 const n=document.createElementNS('http://www.w3.org/2000/svg','svg');
 n.setAttribute('viewBox','0 0 24 24');n.setAttribute('class','icon');n.setAttribute('aria-hidden','true');
 const p=document.createElementNS(n.namespaceURI,'path');p.setAttribute('d',paths[name]);n.append(p);return n;
}
document.querySelectorAll('[data-icon]').forEach(n=>n.prepend(icon(n.dataset.icon)));
