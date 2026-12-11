
/* Artoo build with a modern GCC: the 3.10 ARM get_user()/put_user() pin their
 * arguments with register variables, which newer GCC no longer honours inside
 * asm, so __asmeq() fails to assemble. Use the copy_*_user() functions instead
 * (same semantics: 0 or -EFAULT). */
#undef get_user
#define get_user(x, p) ({ __typeof__(*(p)) __gu_v; int __gu_e = \
	copy_from_user(&__gu_v, (p), sizeof(__gu_v)) ? -EFAULT : 0; \
	(x) = __gu_v; __gu_e; })
#undef put_user
#define put_user(x, p) ({ __typeof__(*(p)) __pu_v = (x); \
	copy_to_user((p), &__pu_v, sizeof(__pu_v)) ? -EFAULT : 0; })
