// Poll project status on project pages without a full refresh.
(function(){
  var match = window.location.pathname.match(/^\/project\/(\d+)$/);
  if(!match) return;
  var id = match[1];
  function tick(){
    fetch('/api/projects/' + id).then(function(r){return r.json();}).then(function(data){
      if(data.status === 'completed' || data.status === 'failed'){
        if(!document.querySelector('video.preview')) window.location.reload();
      } else {
        setTimeout(tick, 3000);
      }
    }).catch(function(){ setTimeout(tick, 5000); });
  }
  setTimeout(tick, 2500);
})();
