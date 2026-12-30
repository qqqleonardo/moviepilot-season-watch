import test from 'node:test'
import assert from 'node:assert/strict'
import { client, unwrap } from '../theme/api.js'

for (const shape of [v=>v, v=>({success:true,message:'',data:v}), v=>({status:200,data:{success:true,message:'',data:v}})]) {
  test(`theme API handles host response ${shape.toString()}`, async () => {
    const state={items:[],stats:{total:0},progress:{busy:false}}
    const calls=[]
    const api=client({get: async (path,options) => {
      calls.push([path, options]);
      return shape(path.endsWith('/settings')?{config:{preview:true}}:(path.includes('/audio/')||path.includes('/poster/'))?new Blob(['test']):state)
    },post:async (path,data)=>{calls.push([path,data]);return shape({accepted:true})}},'ThemeMusic')
    assert.deepEqual(await api.state(2,'Film','missing','tv'),state)
    assert.deepEqual(calls[0][1].params,{page:2,search:'Film',status:'missing',kind:'tv'})
    assert.deepEqual(await api.state(1,'','all'),state)
    assert.deepEqual(calls[1][1].params,{page:1,search:'',status:'all',kind:'all'})
    assert.equal((await api.settings()).config.preview,true)
    assert.equal((await api.audio('abc')).size,4)
    assert.equal((await api.poster('abc')).size,4)
    await api.scan();await api.action('123','source',{url:'https://youtu.be/abcdefghijk'})
    assert.deepEqual(calls.at(-1),['plugin/ThemeMusic/action',{id:'123',action:'source',url:'https://youtu.be/abcdefghijk'}])
  })
}
test('invalid state and business failures are not shown as an empty library',async()=>{
  assert.throws(()=>unwrap({success:false,message:'失败',data:null}),/失败/)
  await assert.rejects(client({get:async()=>({})}).state(1,'','all'),/格式/)
  await assert.rejects(client({get:async()=>({success:false,message:'权限不足'})}).state(1,'','all'),/权限不足/)
})
