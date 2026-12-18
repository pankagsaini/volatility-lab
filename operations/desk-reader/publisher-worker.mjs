import {WorkerEntrypoint} from 'cloudflare:workers';
import {uploadBucket} from './publisher.mjs';
export {default} from './publisher.mjs';

export class AssetUpload extends WorkerEntrypoint {
  async send(url,token,entries) {
    if(url!=='https://api.cloudflare.com/client/v4/accounts/'+this.env.ACCOUNT+'/workers/assets/upload?base64=true')
      throw Error('upload destination');
    return uploadBucket(url,token,entries);
  }
}
