"use strict";
const canvas=document.querySelector("canvas");
const gl=canvas.getContext("webgl",{antialias:true,alpha:true,preserveDrawingBuffer:true});
if (!gl) {
  document.getElementById("hint").textContent="Включите WebGL для просмотра модели";
  throw Error("WebGL unavailable");
}
const program=gl.createProgram();
function shader(type,source) {
  const part=gl.createShader(type);
  gl.shaderSource(part,source);
  gl.compileShader(part);
  if (!gl.getShaderParameter(part,gl.COMPILE_STATUS)) throw Error(gl.getShaderInfoLog(part));
  gl.attachShader(program,part);
}
shader(gl.VERTEX_SHADER,`
  attribute vec3 pos, normal;
  uniform vec3 shift, right, up, eye, centre;
  uniform vec2 scale;
  varying vec3 p,n,view;
  void main(){
    p=pos; n=normal;
    vec3 rel=p+shift-centre;
    float depth=dot(eye,rel);
    view=eye*560.-rel;
    gl_Position=vec4(vec2(dot(right,rel),dot(up,rel))*scale,-depth/290.,1.-depth/560.);
  }`);
shader(gl.FRAGMENT_SHADER,`
  precision highp float;
  uniform vec3 colour;
  uniform int layer;
  uniform sampler2D screen;
  varying vec3 p,n,view;
  float noise(vec2 q){return fract(sin(dot(q,vec2(12.9898,78.233)))*43758.54);}
  void main(){
    vec3 v=normalize(view),l=normalize(vec3(-.44,-.58,.85)),h=normalize(v+l);
    float fres=pow(1.-clamp(dot(n,v),0.,1.),3.);
    float diffuse=max(0.,dot(n,l));
    float spec=pow(max(0.,dot(n,h)),24.);
    vec3 c=colour*(.66+.48*diffuse)+.10*fres+.11*spec;
    if(layer==2){
      float grains=noise(floor(vec2(p.x*0.04,p.z*21.)))*.045;
      c=colour*(.78+.22*diffuse+grains+.07*sin(p.x*.095+p.z*.03))+.16*spec;
      if(p.y>2.86 && p.y<2.96 && n.y<-.9) c=vec3(.11,.12,.13);
    }
    if(layer==3){
      float a=p.x/84.+(p.z-${geometry.screenZ.toFixed(3)})/30.;
      c+=.12*exp(-60.*(a-.18)*(a-.18))+.04*exp(-20.*(a+.42)*(a+.42));
      if(abs(n.y)<.2) c+=.08;
    }
    if(layer==11 && n.y<-.9){
      vec2 uv=vec2(p.x/21.74+.5,.5-(p.z-${geometry.screenZ.toFixed(3)})/10.86);
      if(uv.x>0. && uv.x<1. && uv.y>0. && uv.y<1.)
        c+=texture2D(screen,uv).r*vec3(.65,1.,1.);
    }
    if(layer<2){
      c+=.032*noise(floor((p.xy+p.z)*16.));
      if(p.z>17.15 && p.z<17.65)c*=.48;
      if(n.z>.98)c+=.045*(1.-p.x/75.);
    }
    gl_FragColor=vec4(c,1.);
  }`);
gl.linkProgram(program);
if (!gl.getProgramParameter(program,gl.LINK_STATUS)) throw Error(gl.getProgramInfoLog(program));
gl.useProgram(program);
gl.enable(gl.DEPTH_TEST);
gl.enable(gl.CULL_FACE);
const loc=name=>gl.getUniformLocation(program,name);
const bytes=s=>Uint8Array.from(atob(s),x=>x.charCodeAt(0));
const models=geometry.parts.map(([data,color,delta,id])=>{
  const buf=gl.createBuffer(),raw=bytes(data);
  gl.bindBuffer(gl.ARRAY_BUFFER,buf);
  gl.bufferData(gl.ARRAY_BUFFER,raw,gl.STATIC_DRAW);
  return {buf,count:raw.length/24,delta,id,rgb:color.match(/../g).map(x=>parseInt(x,16)/255)};
});
const tx=gl.createTexture();
gl.bindTexture(gl.TEXTURE_2D,tx);
gl.texImage2D(gl.TEXTURE_2D,0,gl.LUMINANCE,128,64,0,gl.LUMINANCE,gl.UNSIGNED_BYTE,bytes(geometry.pixels));
for(const f of [gl.TEXTURE_MIN_FILTER,gl.TEXTURE_MAG_FILTER]) gl.texParameteri(gl.TEXTURE_2D,f,gl.LINEAR);
let alignment=false;
let az=.48,el=.32,exploded=false,zoom=1;
function draw(){
  const ratio=Math.min(devicePixelRatio,2);
  const w=canvas.width=canvas.clientWidth*ratio, h=canvas.height=canvas.clientHeight*ratio;
  gl.viewport(0,0,w,h);
  gl.clear(gl.COLOR_BUFFER_BIT|gl.DEPTH_BUFFER_BIT);
  const x=Math.sin(az),y=Math.cos(az),u=Math.sin(el),v=Math.cos(el);
  gl.uniform3f(loc("eye"),x*v,-y*v,u);
  gl.uniform3f(loc("up"),-x*u,y*u,v);
  gl.uniform3f(loc("right"),y,x,0);
  gl.uniform3f(loc("centre"),0,alignment?5:exploded?20:42,alignment?geometry.screenZ:exploded?34:20);
  const scale=alignment?zoom*Math.min(w/36,h/21)*2:zoom*Math.min(w/(exploded?232:213),h/(exploded?196:119))*2;
  gl.uniform2f(loc("scale"),scale/w,scale/h);
  for(const m of models) {
    gl.uniform3fv(loc("shift"),exploded?m.delta:[0,0,0]);
    gl.uniform3fv(loc("colour"),m.rgb);
    gl.uniform1i(loc("layer"),m.id);
    gl.bindBuffer(gl.ARRAY_BUFFER,m.buf);
    for(const [name,offset] of [["pos",0],["normal",12]]) {
      const a=gl.getAttribLocation(program,name);
      gl.enableVertexAttribArray(a);
      gl.vertexAttribPointer(a,3,gl.FLOAT,false,24,offset);
    }
    gl.drawArrays(gl.TRIANGLES,0,m.count);
  }
}
const buttons=document.querySelectorAll("button");
buttons.forEach(b=>b.onclick=()=>{
  const key=b.dataset.view;
  [az,el]={main:[.48,.32],front:[0,0],oled:[0,0],back:[2.68,.37],open:[-.52,.46]}[key];
  alignment=key==="oled";
  gl.texSubImage2D(gl.TEXTURE_2D,0,0,0,128,64,gl.LUMINANCE,gl.UNSIGNED_BYTE,
    bytes(alignment?geometry.pattern:geometry.pixels));
  zoom=1;exploded=key==="open";
  buttons.forEach(t=>t.setAttribute("aria-pressed",String(t===b)));
  document.getElementById("hint").textContent=alignment?"Плата 25,2 × 26 мм · окно 23,8 × 14,6 мм":exploded?"Плата и радиатор показаны условно":"Поверните мышью или пальцем";
  draw();
});
canvas.onpointerdown=e=>canvas.setPointerCapture(e.pointerId);
canvas.onpointermove=e=>{
  if(!canvas.hasPointerCapture(e.pointerId))return;
  az-=e.movementX*.009; el=Math.max(-1.5,Math.min(1.5,el+e.movementY*.009));draw();
};
canvas.onwheel=e=>{e.preventDefault();zoom=Math.max(.56,Math.min(2.7,zoom*Math.exp(-e.deltaY*.001)));draw();};
window.addEventListener("resize",draw);draw();
