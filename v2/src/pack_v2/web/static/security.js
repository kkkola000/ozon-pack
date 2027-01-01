(() => {
  const error=document.querySelector('[data-security-error]');
  const questions={one:'Завершить выбранный сеанс?',user:'Завершить все сеансы сотрудника, кроме текущего?',others:'Завершить все сеансы всех пользователей, кроме текущего?'};
  document.querySelectorAll('[data-revoke]').forEach(button=>{
    button.addEventListener('click',async ()=>{
      const {revoke,id}=button.dataset;
      if (!confirm(questions[revoke])) return;
      const body=revoke==='one'?{session_id:id}:{all_others:true,user_id:revoke==='user'?id:null};
      button.disabled=true;error.hidden=true;
      try {
        const response=await fetch('/api/v2/security/revoke',{method:'POST',
          headers:{'Content-Type':'application/json','X-CSRF-Token':document.querySelector('meta[name=csrf-token]').content},
          body:JSON.stringify(body)});
        if (!response.ok) throw new Error('Не удалось завершить сеанс. Обновите список.');
        location.reload();
      } catch(e) {error.textContent=e.message;error.hidden=false;button.disabled=false;}
    });
  });
})();
