// A session-local recovery copy. It never changes the saved scene by itself.
export function createSceneDraft(storage, identity, previousIdentities=[]) {
 const key='courtside:scene-draft:v1:'+JSON.stringify(identity);
 const previousKeys=previousIdentities.map(value=>'courtside:scene-draft:v1:'+JSON.stringify(value)).filter(value=>value!==key);
 return {
  read(){for(const candidate of [key,...previousKeys]){try{const data=JSON.parse(storage.getItem(candidate)||'null');if(data?.schema===1&&data.state&&Array.isArray(data.state.entities))return data;}catch{}}return null;},
  write(state){try{storage.setItem(key,JSON.stringify({schema:1,updatedAt:new Date().toISOString(),state}));return true;}catch{return false;}},
  clear(){for(const candidate of [key,...previousKeys]){try{storage.removeItem(candidate);}catch{}}},
 };
}
