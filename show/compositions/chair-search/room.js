import * as THREE from 'three';

const palette = {
  foundation: '#333b3c', floor: '#586066', leftWall: '#5a6261', backWall: '#6b716f',
  trim: '#788584', framing: '#333d3f', glass: '#526d74', black: '#323c3c',
  timber: '#736455', edge: '#837563', textile: '#637772', cushion: '#758480',
  linen: '#8a8d80', paper: '#9c9e8c', book: '#687f80', brick: '#876e60',
  oak: '#bd8c66', oakLight: '#d4a47b', oakDark: '#90684e', brass: '#b08c62',
};

export function createRoom() {
  const group = new THREE.Group();
  group.name = 'room';
  const chair = new THREE.Group();
  chair.name = 'chair';
  const target = new THREE.Vector3(5.5, 0.8, 5.5);
  const materials = new Map();
  const unitBox = new THREE.BoxGeometry(1, 1, 1);
  const arch = new THREE.Group();
  arch.name = 'architecture';
  group.add(arch, chair);

  function material(key) {
    if (!materials.has(key)) {
      const code = palette[key] ?? key;
      materials.set(key, new THREE.MeshStandardMaterial({ color: code, roughness: 0.88 }));
    }
    return materials.get(key);
  }
  function mesh(parent, geometry, key, x, y, z) {
    const object = new THREE.Mesh(geometry, material(key));
    object.position.set(x, y, z);
    parent.add(object);
    return object;
  }
  function box(parent, x, y, z, w, h, d, key) {
    const object = mesh(parent, unitBox, key, x, y, z);
    object.scale.set(w, h, d);
    return object;
  }
  function turned(parent, from, to, lower, upper, key, sides = 10) {
    const a = new THREE.Vector3(...from), b = new THREE.Vector3(...to);
    const direction = b.clone().sub(a);
    const center = a.clone().lerp(b, 0.5);
    const geometry = new THREE.CylinderGeometry(upper, lower, direction.length(), sides);
    const object = mesh(parent, geometry, key, center.x, center.y, center.z);
    object.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), direction.normalize());
    return object;
  }
  function lines(parent, segments, color, opacity) {
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.Float32BufferAttribute(segments.flat(2), 3));
    const line = new THREE.LineSegments(geometry, new THREE.LineBasicMaterial({ color, opacity, transparent: true, depthWrite: false }));
    parent.add(line);
  }

  // Open cutaway. A reveal in the back wall gives the window real depth.
  box(arch, 4, -0.12, 4, 8, 0.23, 8, 'foundation');
  box(arch, 4, -0.021, 4, 7.98, 0.04, 7.98, 'floor');
  box(arch, 0.065, 1.57, 4, 0.13, 3.14, 8, 'leftWall');
  const left = 1.2, right = 5.8, sill = 1.0, lintel = 2.82;
  box(arch, left/2, 1.57, 0.066, left, 3.14, 0.13, 'backWall');
  box(arch, (right+8)/2, 1.57, 0.066, 8-right, 3.14, 0.13, 'backWall');
  box(arch, (right+left)/2, sill/2, 0.066, right-left, sill, 0.13, 'backWall');
  box(arch, (right+left)/2, (lintel+3.14)/2, 0.066, right-left, 3.14-lintel, 0.13, 'backWall');
  box(arch, 4, 0.09, 0.16, 7.92, 0.16, 0.06, 'framing');
  box(arch, 0.16, 0.09, 4, 0.06, 0.16, 7.92, 'framing');
  box(arch, 4, 3.145, 0.068, 8, 0.04, 0.17, 'trim');
  box(arch, 0.068, 3.145, 4, 0.17, 0.04, 8, 'trim');
  box(arch, 3.5, 1.91, 0.04, right-left, lintel-sill, 0.022, 'glass');
  for (const x of [left, 2.73, 4.27, right]) box(arch, x, 1.91, 0.14, 0.066, 1.88, 0.08, 'framing');
  for (const y of [sill, 2.32, lintel]) box(arch, 3.5, y, 0.135, right-left, 0.057, 0.076, 'framing');
  box(arch, 3.5, 0.985, 0.18, 4.79, 0.085, 0.28, 'trim');
  const floorJoints = [];
  for (let j = 1; j < 16; j++) floorJoints.push([[0.15, 0.007, j*0.5],[8, 0.007, j*0.5]]);
  for (let j = 0; j < 16; j++) for (let x = 1+(j%3)*0.7; x < 8; x += 2.3) floorJoints.push([[x,0.007,j*0.5],[x,0.007,(j+1)*0.5]]);
  lines(arch, floorJoints, '#303a3c', 0.47);

  // A compact fabric sofa along the far side and a low coffee table.
  const sofa = new THREE.Group();
  sofa.position.set(1.42, 0, 4.18);
  group.add(sofa);
  box(sofa, 0, 0.20, 0, 1.18, 0.24, 3.13, 'black');
  box(sofa, 0.02, 0.39, 0, 1.45, 0.30, 3.40, 'textile');
  for (const z of [-1.56,1.56]) box(sofa, 0.01, 0.65, z, 1.41, 0.43, 0.23, 'textile');
  box(sofa, -0.57, 0.79, 0, 0.27, 0.78, 3.17, 'textile').rotation.z = 0.07;
  for (const z of [-0.76,0.76]) {
    box(sofa,0.14,0.61,z,0.99,0.20,1.43,'cushion');
    box(sofa,-0.34,0.94,z,0.19,0.49,1.40,'cushion').rotation.z = 0.12;
  }
  box(sofa,-0.02,0.88,-1.13,0.19,0.44,0.48,'linen').rotation.z = 0.25;
  const table = new THREE.Group();
  table.position.set(3.18, 0, 3.53);
  group.add(table);
  box(table,0,0.54,0,0.91,0.085,1.63,'timber');
  for (const z of [-0.62,0.62]) box(table,0,0.25,z,0.65,0.50,0.07,'framing');
  box(table, 0.04, 0.607, -0.18,0.42,0.048,0.55,'paper').rotation.y = 0.08;
  box(table, 0.02, 0.646, -0.16,0.40,0.03,0.50,'book').rotation.y = 0.18;
  turned(table,[-0.12,0.583,0.44],[-0.12,0.73,0.44],0.079,0.087,'linen',14);

  // Low storage with display shelving and small volumes, against the back wall.
  box(arch,6.64,0.39,0.57,1.93,0.7,0.76,'timber');
  box(arch,6.64,0.77,0.55,2.04,0.08,0.84,'edge');
  for (const x of [6.16,7.11]) {
    box(arch,x,0.40,0.961,0.91,0.58,0.035,'#676457');
    box(arch,x+0.29,0.58,0.993,0.16,0.025,0.023,'framing');
  }
  for (const y of [1.38,2.12]) box(arch,6.70,y,0.37,1.72,0.07,0.51,'edge');
  for (let i=0; i<6;i++) {
    const h=0.33+(i%3)*0.057;
    const volume=box(arch,6.05+i*0.10,1.417+h/2,0.39,0.087,h,0.28,['book','linen','brick'][i%3]);
    if(i===5) volume.rotation.z=-0.12;
  }
  turned(arch,[7.15,2.155,0.38],[7.15,2.43,0.38],0.12,0.09,'paper',20);
  box(arch,6.41,2.18,0.37,0.42,0.045,0.26,'book');
  box(arch,6.39,2.225,0.37,0.39,0.045,0.25,'linen');

  // Framed architectural print. Its drawn linework sits just inside the mat.
  box(arch,0.157,2.06,4.55,0.055,1.11,1.82,'framing');
  box(arch,0.191,2.06,4.55,0.018,1.01,1.72,'linen');
  const print=[];
  for(const [z,y,w,h] of [[4.15,1.95,0.42,0.32],[4.57,1.95,0.48,0.32],[4.15,2.27,0.9,0.12]]) {
    const x=0.205;
    print.push([[x,y,z],[x,y,z+w]],[[x,y,z+w],[x,y+h,z+w]],[[x,y+h,z+w],[x,y+h,z]],[[x,y+h,z],[x,y,z]]);
  }
  lines(arch, print, '#46504d', 0.90);

  // Four turned legs, side stretchers, shaped seat and curved ladder back.
  chair.position.set(5.5, 0, 5.5);
  chair.rotation.y = -0.10;
  for (const sx of [-1,1]) {
    for (const sz of [-1,1]) {
      turned(chair,[sx*0.347,0.036,sz*0.322],[sx*0.281,0.754,sz*0.275],0.029,0.055,'oak',14);
      turned(chair,[sx*0.347,0.0,sz*0.323],[sx*0.347,0.042,sz*0.322],0.028,0.031,'oakDark');
    }
    turned(chair,[sx*0.32,0.32,-0.29],[sx*0.32,0.32,0.295],0.026,0.026,'oakDark');
    turned(chair,[sx*0.28,0.70,-0.266],[sx*0.30,1.62,-0.355],0.055,0.045,'oak');
  }
  turned(chair,[-0.32,0.32,0.008],[0.32,0.32,0.008],0.024,0.024,'oakDark');
  for(const z of [-0.281,0.281]) box(chair,0,0.716,z,0.62,0.096,0.060,'oakDark');
  for(const x of [-0.278,0.278]) box(chair,x,0.716,0,0.060,0.096,0.60,'oak');
  const seatOutline = new THREE.Shape();
  seatOutline.moveTo(-0.30,-0.34); seatOutline.quadraticCurveTo(-0.375,-0.34,-0.375,-0.235);
  seatOutline.lineTo(-0.337,0.25); seatOutline.quadraticCurveTo(-0.335,0.318,-0.273,0.322);
  seatOutline.lineTo(0.273,0.322); seatOutline.quadraticCurveTo(0.335,0.318,0.337,0.25);
  seatOutline.lineTo(0.375,-0.235); seatOutline.quadraticCurveTo(0.375,-0.34,0.30,-0.34); seatOutline.closePath();
  const seat = mesh(chair,new THREE.ExtrudeGeometry(seatOutline,{depth:0.066,bevelEnabled:true,bevelSize:0.014,bevelThickness:0.014,bevelSegments:2,curveSegments:5}), 'oakLight',0,0.755,0);
  seat.rotation.x = -Math.PI/2;
  // Horizontal curves follow the concave back around the sitter's shoulders.
  function backSlat(y, height, depth, key) {
    const positions=[], indices=[], n=10;
    for(let i=0;i<=n;i++) {
      const u=i/n*2-1, x=u*0.326, z=-0.366+0.073*u*u;
      positions.push(x,y-height/2,z, x,y+height/2,z, x,y-height/2,z+depth, x,y+height/2,z+depth);
      if(i===n) continue;
      const p=i*4;
      for (const [a,b] of [[0,1],[1,3],[3,2],[2,0]]) indices.push(p+a,p+a+4,p+b,p+b,p+a+4,p+b+4);
    }
    indices.push(0,1,2,2,1,3, n*4,n*4+2,n*4+1,n*4+2,n*4+3,n*4+1);
    const geometry=new THREE.BufferGeometry();
    geometry.setAttribute('position',new THREE.Float32BufferAttribute(positions,3));
    geometry.setIndex(indices); geometry.computeVertexNormals();
    const slat=mesh(chair,geometry,key,0,0,0);
    slat.material.side=THREE.DoubleSide;
  }
  backSlat(1.27, 0.10, 0.045, 'oak');
  backSlat(1.52, 0.17, 0.054, 'oakLight');
  const grain=[];
  for(let i=0;i<5;i++) {
    const x=-0.235+i*0.107;
    for(let j=0;j<5;j++) {
      const z=-0.22+j*0.083, next=z+0.083;
      grain.push([[x+0.008*Math.sin(i+z*12),0.836,z],[x+0.008*Math.sin(i+next*12),0.836,next]]);
    }
  }
  lines(chair,grain,'#967351',0.32);
  return { group, chair, target };
}
