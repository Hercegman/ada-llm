/**
 * Prints a password hash for the users file.
 * Usage: npm run hash-password            (prompts, input hidden)
 *        printf '%s' "$PW" | npm run -s hash-password
 * The password is never taken from an argument, so it stays out of shell history.
 */
import { hashPassword } from './auth/password.ts';

function readHidden(prompt: string): Promise<string> {
  const { stdin, stderr } = process;
  stderr.write(prompt);
  stdin.setRawMode(true); // raw mode: no echo, one key at a time
  stdin.setEncoding('utf8');
  return new Promise((resolve, reject) => {
    let value = '';
    const finish = (): void => {
      stdin.setRawMode(false);
      stdin.pause();
      stdin.off('data', onData);
      stderr.write('\n');
    };
    const onData = (chunk: string): void => {
      for (const char of chunk) {
        if (char === '\r' || char === '\n') {
          finish();
          return resolve(value);
        }
        if (char === '\u0003') {
          finish();
          return reject(new Error('Cancelled'));
        }
        if (char === '\u007f' || char === '\b') value = value.slice(0, -1);
        else value += char;
      }
    };
    stdin.on('data', onData);
  });
}

async function readPiped(): Promise<string> {
  let value = '';
  for await (const chunk of process.stdin.setEncoding('utf8')) value += chunk;
  return value.replace(/\r?\n$/, '');
}

const password = process.stdin.isTTY
  ? await readHidden('Password: ')
  : await readPiped();

if (password.length < 8) {
  console.error('Password must be at least 8 characters.');
  process.exit(1);
}
console.log(await hashPassword(password));
