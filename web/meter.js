// The idle ticks show the time base. Only microphone samples set the height of live bars.
export function mountMeter(canvas,stream) {
  let ctx,analyser,data,frame,lastDraw=0;
  if(stream){
    try {
      ctx=new (window.AudioContext || window.webkitAudioContext)();
      analyser=ctx.createAnalyser(); analyser.fftSize=256;
      ctx.createMediaStreamSource(stream).connect(analyser); data=new Uint8Array(analyser.fftSize);
      ctx.resume().catch(()=>{});
    } catch { /* The recorder can capture without a preview on this browser. */ }
  }
  const style = getComputedStyle(canvas);
  const activeColor = style.getPropertyValue("--brand").trim();
  const idleColor = style.getPropertyValue("--meter-idle").trim();
  const history=new Float32Array(96);
  function draw(time=0) {
    const w=canvas.clientWidth,h=canvas.clientHeight,dpr=Math.min(window.devicePixelRatio||1,2);
    if(!w||!h) return;
    canvas.width=Math.round(w*dpr); canvas.height=Math.round(h*dpr);
    const g=canvas.getContext('2d');g.scale(dpr,dpr);
    const mid=Math.round(h/2), count=Math.min(history.length,Math.floor(w/5));
    if(analyser) {
      analyser.getByteTimeDomainData(data);
      let sum=0; for(const value of data) sum+=((value-128)/128)**2;
      history.copyWithin(0,1);history[history.length-1]=Math.min(1,Math.sqrt(sum/data.length)*4);
    }
    g.lineWidth=2;g.lineCap='round';
    for(let i=0;i<count;i++){
      const x=3+i*(w-6)/Math.max(1,count-1), level=history[history.length-count+i];
      const bar=Math.max(1,level*(h*.45));
      g.strokeStyle=level>.01?activeColor:idleColor;g.beginPath();g.moveTo(x,mid-bar);g.lineTo(x,mid+bar);g.stroke();
    }
  }
  const observer=new ResizeObserver(()=>draw());observer.observe(canvas);
  function tick(time){if(time-lastDraw>85){lastDraw=time;draw(time);}frame=requestAnimationFrame(tick);}
  if(analyser)frame=requestAnimationFrame(tick);else draw();
  return ()=>{observer.disconnect();cancelAnimationFrame(frame);ctx?.close().catch(()=>{});};
}
