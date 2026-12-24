// SQLite facade for deterministic tests. Native D1 metering is checked separately.
import assert from 'node:assert/strict';
export function database(sql,cache=false) {
  const env={sql,reads:0,writes:0,proofLoads:0,peak:0,prepare(q){
    if(cache){
      assert.match(q,/^(SELECT (CASE WHEN EXISTS\(SELECT 1 FROM|minute,)|DELETE FROM (chains|books) WHERE minute=\? AND (expiry|label)=\? AND symbol=\? AND minute<\?$)/);
    }else assert.match(q,/^(SELECT (data FROM daily|\* FROM iv)|INSERT OR IGNORE INTO daily|UPDATE daily SET data=)/);
    const stmt=sql.prepare(q);
    if(q.includes('ORDER BY id LIMIT 241'))env.proofLoads++;
    return {bind:(...args)=>{
      if(!env.plans.has(q)){
        const plan=sql.prepare('EXPLAIN QUERY PLAN '+q).all(...args);
        assert(!plan.some(p=>/SCAN (chains|books|iv|daily)/.test(p.detail)));
        if(cache)assert(plan.some(p=>/USING PRIMARY KEY/.test(p.detail)));
        env.plans.add(q);
      }
      const execute=()=>{
        const reading=q.startsWith('SELECT');
        const rows=reading?stmt.all(...args):[];
        const changes=reading?0:stmt.run(...args).changes;
        const reads=env.cost??(reading?rows.length:2);
        env.reads+=reads;env.writes+=changes;
        return {success:true,meta:{changes,rows_read:reads,rows_written:changes},results:rows};
      };
      return {all:execute,run:execute};
    }};
  },plans:new Set(),async batch(items){
    assert(items.length>0 && items.length<=76);
    if(items.length>2 || (cache && items.length===2 && env.calls)){
      env.beforeBatch?.();
    }
    env.peak=Math.max(env.peak,items.length);
    sql.exec('BEGIN');
    try{
      const out=items.map(v=>v.run());
      sql.exec('COMMIT');
      return out;
    }catch(e){sql.exec('ROLLBACK');throw e;}
  }};
  return env;
}
