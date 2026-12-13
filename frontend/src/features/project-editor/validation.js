export const MAX_NAME_LENGTH = 200;

export function validateName(name, missing) {
  const value = name.trim();
  if (!value) {
    return missing;
  }
  if (value.length > MAX_NAME_LENGTH) {
    return `Не длиннее ${MAX_NAME_LENGTH} символов`;
  }
  return null;
}

export const MAX_INTEGER = 2 ** 31 - 1;

export function validatePositiveInteger(value, invalidMessage) {
  const text = String(value).trim();
  if (!/^\d+$/.test(text) || Number(text) <= 0) {
    return invalidMessage;
  }
  if (Number(text) > MAX_INTEGER) {
    return `Укажите целое число от 1 до ${MAX_INTEGER}`;
  }
  return null;
}

export const validateStudentCount = (value) =>
  validatePositiveInteger(value, "Нужно положительное целое число студентов");
